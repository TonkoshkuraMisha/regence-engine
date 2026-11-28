#include "uci_ext.hpp"

// Protocol core: the command loop and dispatch, `uci`, `setoption` and `go` (ARCHITECTURE.md §6).

#include <algorithm>
#include <cctype>
#include <chrono>
#include <iostream>
#include <optional>
#include <random>
#include <utility>

#include "diagnostics.hpp"
#include "json_writer.hpp"
#include "uci_parse.hpp"

namespace regence {

using namespace chess;

namespace {

// The score of an `info` line: "cp <n>" or "mate <n>".
std::string uci_score(int score) {
    if (is_mate_score(score)) return "mate " + std::to_string(mate_in_moves(score));
    return "cp " + std::to_string(score);
}

// The request id of the command being handled on this thread (ARCHITECTURE §6, request ids). The protocol thread
// sets it for the duration of one `id <n> <command>`; launch() hands it to the search thread of that command.
thread_local std::optional<std::uint64_t> t_request_id;

class RequestIdScope {
public:
    explicit RequestIdScope(std::uint64_t id) { t_request_id = id; }
    ~RequestIdScope() { t_request_id.reset(); }
    RequestIdScope(const RequestIdScope&) = delete;
    RequestIdScope& operator=(const RequestIdScope&) = delete;
    RequestIdScope(RequestIdScope&&) = delete;
    RequestIdScope& operator=(RequestIdScope&&) = delete;
};

// `<keyword> {...}` with "id":n as the first member; any other line unchanged.
std::string with_request_id(const std::string& line, std::uint64_t id) {
    const std::size_t space = line.find(' ');
    if (space == 0 || space == std::string::npos || space + 1 >= line.size() || line[space + 1] != '{') return line;
    const bool keyword = std::all_of(line.begin(), line.begin() + static_cast<std::ptrdiff_t>(space),
                                     [](char c) { return (c >= 'a' && c <= 'z') || c == '_'; });
    if (!keyword) return line;
    const bool empty = space + 2 < line.size() && line[space + 2] == '}';
    return line.substr(0, space + 2) + "\"id\":" + std::to_string(id) + (empty ? "" : ",") + line.substr(space + 2);
}

// `line` without its first `n` whitespace-separated tokens and the blanks after them.
std::string after_tokens(const std::string& line, int n) {
    std::size_t i = 0;
    const auto blank = [&](std::size_t k) { return std::isspace(static_cast<unsigned char>(line[k])) != 0; };
    for (int k = 0; k < n; ++k) {
        while (i < line.size() && blank(i)) ++i;
        while (i < line.size() && !blank(i)) ++i;
    }
    while (i < line.size() && blank(i)) ++i;
    return line.substr(i);
}

}  // namespace

UciEngine::UciEngine(std::size_t hash_mb) : board_(constants::STARTPOS), searcher_(hash_mb), hash_mb_(hash_mb) {
    searcher_.set_personality(personality_);
    reseed();
}

UciEngine::~UciEngine() {
    stop_requested_ = true;
    searcher_.request_stop();
    if (worker_.joinable()) worker_.join();
}

void UciEngine::reseed() {
    if (personality_.seed != 0) {
        rng_.seed(personality_.seed);
    } else {
        std::random_device rd;
        const std::uint64_t entropy = (static_cast<std::uint64_t>(rd()) << 32U) ^ rd();
        rng_.seed(entropy ^ static_cast<std::uint64_t>(std::chrono::steady_clock::now().time_since_epoch().count()));
    }
}

std::string UciEngine::move_str(const Move& m) const { return uci::moveToUci(m, chess960_); }

void UciEngine::emit(const std::string& line) {
    const std::string tagged = t_request_id ? with_request_id(line, *t_request_id) : std::string();
    std::lock_guard<std::mutex> lock(out_mutex_);
    std::cout << (t_request_id ? tagged : line) << '\n' << std::flush;
}

void UciEngine::emit_error(const std::string& command, const std::string& message) {
    JsonWriter w;
    w.begin_object().field("command", command).field("message", message).end_object();
    emit("error " + w.str());
}

void UciEngine::wait_search() {
    if (worker_.joinable()) worker_.join();
}

void UciEngine::launch(std::function<void()> job) {
    wait_search();
    stop_requested_ = false;
    searcher_.reset_stop();
    worker_ = std::thread([job = std::move(job), id = t_request_id]() {
        t_request_id = id;  // the replies of this command's search carry its request id
        job();
    });
}

void UciEngine::loop(std::istream& in) {
    std::string line;
    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (!handle(line)) return;
    }
    // EOF: let a finite search finish (scripted use), abort an infinite one.
    if (infinite_running_ || ponder_running_) {
        stop_requested_ = true;
        searcher_.request_stop();
    }
    wait_search();
    handle("quit");
}

bool UciEngine::handle(const std::string& line) {
    const auto t = split(line);
    if (t.empty()) return true;
    const std::string cmd = lower(t[0]);

    if (cmd == "id") {  // id <n> <command>: the replies of <command> carry "id":n (ARCHITECTURE §6)
        std::uint64_t id = 0;
        if (t.size() < 2 || !parse_number(t[1], id) || id > MAX_REQUEST_ID) {
            emit_error("id", "usage: id <0..9007199254740991> <command>");
            return true;
        }
        if (t.size() > 2 && lower(t[2]) == "id") {
            emit_error("id", "a command may have only one id prefix");
            return true;
        }
        const RequestIdScope scope(id);
        if (t.size() == 2) {
            emit_error("id", "missing command");
            return true;
        }
        return handle(after_tokens(line, 2));
    }

    if (cmd == "quit") {
        stop_requested_ = true;
        searcher_.request_stop();
        wait_search();
        return false;
    }
    if (cmd == "stop") {
        stop_requested_ = true;
        searcher_.request_stop();
        wait_search();
        return true;
    }
    if (cmd == "isready") {
        emit("readyok");
        return true;
    }
    if (cmd == "uci") {
        cmd_uci();
        return true;
    }
    if (cmd == "ponderhit") {
        // exchange() so that a ponderhit racing with the end of the search is consumed exactly once.
        if (ponder_running_.exchange(false))
            searcher_.ponderhit();
        else
            emit("info string ponderhit ignored: not pondering");
        return true;
    }

    // Every remaining command needs the engine to be idle.
    wait_search();

    if (cmd == "ucinewgame") {
        searcher_.clear();
        board_ = Board(constants::STARTPOS, chess960_);
    } else if (cmd == "setoption") {
        cmd_setoption(t);
    } else if (cmd == "position") {
        cmd_position(t);
    } else if (cmd == "go") {
        cmd_go(t);
    } else if (cmd == "analyse" || cmd == "analyze") {
        cmd_analyse(t);
    } else if (cmd == "explain") {
        cmd_explain(t);
    } else if (cmd == "analyze_move") {
        cmd_analyze_move(t);
    } else if (cmd == "set_personality") {
        cmd_set_personality(line);
    } else if (cmd == "eval_json" || cmd == "trace") {
        cmd_eval_json(t);
    } else if (cmd == "perft") {
        cmd_perft(t, false);
    } else if (cmd == "divide") {
        cmd_perft(t, true);
    } else if (cmd == "see") {
        cmd_see(t);
    } else if (cmd == "replay") {
        cmd_replay(t);
    } else if (cmd == "eval_params") {
        cmd_eval_params(t);
    } else if (cmd == "eval_coeffs") {
        cmd_eval_coeffs();
    } else if (cmd == "bench") {
        cmd_bench(t);
    } else if (cmd == "book") {
        cmd_book(t);
    } else if (cmd == "bot_sample") {
        cmd_bot_sample(t);
    } else if (cmd == "protocol") {
        if (t.size() != 1) {
            emit_error("protocol", "usage: protocol");
        } else {
            JsonWriter w;
            w.begin_object().field("version", PROTOCOL_VERSION).field("minor", PROTOCOL_MINOR).end_object();
            emit("protocol " + w.str());
        }
    } else if (cmd == "allocs") {
        JsonWriter w;
        w.begin_object().field("count", allocation_count()).end_object();
        emit("allocs " + w.str());
    } else if (cmd == "d") {
        emit("fen " + board_.getFen());
    } else {
        emit("info string unknown command: " + t[0]);
    }
    return true;
}

void UciEngine::cmd_uci() {
    emit(std::string("id name ") + ENGINE_NAME);
    emit(std::string("id author ") + ENGINE_AUTHOR);
    emit("option name Hash type spin default 16 min 1 max 4096");
    emit("option name Clear Hash type button");
    emit("option name MultiPV type spin default 1 min 1 max 64");
    emit("option name PersonalityName type string default neutral");
    emit("option name SearchFeatures type string default all");
    emit("option name W_Material type spin default 100 min 0 max 400");
    emit("option name W_PSQT type spin default 100 min 0 max 400");
    emit("option name W_PawnStructure type spin default 100 min 0 max 400");
    emit("option name W_Mobility type spin default 100 min 0 max 400");
    emit("option name W_KingSafety type spin default 100 min 0 max 400");
    emit("option name W_Threats type spin default 100 min 0 max 400");
    emit("option name W_Space type spin default 100 min 0 max 400");
    emit("option name W_Tempo type spin default 100 min 0 max 400");
    emit("option name Aggression type spin default 100 min 0 max 400");
    emit("option name Caution type spin default 100 min 0 max 400");
    emit("option name Contempt type spin default 0 min -500 max 500");
    emit("option name BotMode type check default false");
    emit("option name TargetElo type spin default 3200 min 400 max 3200");
    emit("option name Temperature type spin default 0 min 0 max 1000");
    emit("option name BotMultiPV type spin default 6 min 1 max 32");
    emit("option name BotSeed type spin default 0 min 0 max 2147483647");
    emit("option name BookFile type string default <empty>");
    emit("option name Ponder type check default false");
    emit("option name Move Overhead type spin default " + std::to_string(DEFAULT_MOVE_OVERHEAD_MS) + " min 0 max " +
         std::to_string(MAX_MOVE_OVERHEAD_MS));
    emit("option name Threads type spin default 1 min 1 max 1");
    emit("option name UCI_LimitStrength type check default false");
    emit("option name UCI_Elo type spin default 3200 min 400 max 3200");
    emit("option name UCI_Chess960 type check default false");
    emit("uciok");
}

void UciEngine::cmd_setoption(const std::vector<std::string>& t) {
    // setoption name <name...> [value <value...>]
    std::string name, value;
    bool in_value = false;
    for (std::size_t i = 1; i < t.size(); ++i) {
        const std::string k = lower(t[i]);
        if (k == "name" && !in_value && name.empty()) continue;
        if (k == "value" && !in_value) {
            in_value = true;
            continue;
        }
        std::string& dst = in_value ? value : name;
        if (!dst.empty()) dst += ' ';
        dst += t[i];
    }
    const std::string key = lower(name);

    if (key == "clear hash") {
        searcher_.clear();
        return;
    }
    if (key == "searchfeatures") {
        SearchFeatures f = searcher_.features();
        std::string err;
        if (!parse_search_features(value, f, err)) {
            emit_error("setoption", "SearchFeatures: " + err);
            return;
        }
        searcher_.set_features(f);
        searcher_.clear();  // no TT entry or history learnt with other switches survives
        emit("info string SearchFeatures: " + search_features_text(f));
        return;
    }
    if (key == "personalityname") {
        personality_.name = value.empty() ? "neutral" : value;
        searcher_.set_personality(personality_);
        return;
    }
    if (key == "botmode") {
        personality_.bot_mode = lower(value) == "true";
        return;
    }
    if (key == "bookfile") {
        if (value.empty() || value == "<empty>") {
            book_.clear();
            return;
        }
        std::string err;
        if (!book_.load(value, err)) {
            emit_error("setoption", "BookFile: " + err);
            return;
        }
        emit("info string BookFile " + std::to_string(book_.entries()) + " entries, " +
             std::to_string(book_.bounds().size()) + " bands");
        return;
    }

    // Standard check options take exactly "true" or "false".
    const bool is_check = key == "ponder" || key == "uci_limitstrength" || key == "uci_chess960";
    if (is_check) {
        const std::string b = lower(value);
        if (b != "true" && b != "false") {
            emit_error("setoption", "option '" + name + "' expects true or false, got: " + value);
            return;
        }
        const bool on = b == "true";
        if (key == "uci_limitstrength") {
            personality_.bot_mode = on;  // the same switch as BotMode
        } else if (key == "uci_chess960") {
            chess960_ = on;
            board_.set960(on);
        }
        // Ponder only tells the engine that the GUI may send `go ponder`; nothing to configure.
        return;
    }

    long long v = 0;
    if (!parse_int(value, v)) {
        emit_error("setoption", "invalid value for option '" + name + "': " + value);
        return;
    }
    auto pct = [&](long long x) { return static_cast<int>(std::clamp<long long>(x, 0, 400)); };

    if (key == "hash") {
        hash_mb_ = static_cast<std::size_t>(std::clamp<long long>(v, 1, 4096));
        searcher_.set_hash(hash_mb_);
        return;
    }
    if (key == "multipv") {
        multipv_ = static_cast<int>(std::clamp<long long>(v, 1, 64));
        return;
    }
    if (key == "move overhead") {
        move_overhead_ = std::clamp<long long>(v, 0, MAX_MOVE_OVERHEAD_MS);
        return;
    }
    if (key == "threads") {
        // One search thread until Lazy SMP (TODO.md M9); a GUI asking for more still gets a working engine.
        if (v != 1) emit("info string Threads " + std::to_string(v) + " not supported; using 1");
        return;
    }

    static const std::pair<const char*, int> weight_names[] = {{"w_material", T_MATERIAL},
                                                               {"w_psqt", T_PSQT},
                                                               {"w_pawnstructure", T_PAWNS},
                                                               {"w_mobility", T_MOBILITY},
                                                               {"w_kingsafety", T_KING_SAFETY},
                                                               {"w_threats", T_THREATS},
                                                               {"w_space", T_SPACE},
                                                               {"w_tempo", T_TEMPO}};
    for (const auto& [n, term] : weight_names) {
        if (key == n) {
            personality_.weights[term] = pct(v);
            searcher_.set_personality(personality_);
            return;
        }
    }
    if (key == "aggression") {
        personality_.aggression = pct(v);
    } else if (key == "caution") {
        personality_.caution = pct(v);
    } else if (key == "contempt") {
        personality_.contempt = static_cast<int>(std::clamp<long long>(v, -500, 500));
    } else if (key == "targetelo" || key == "uci_elo") {
        personality_.target_elo = static_cast<int>(std::clamp<long long>(v, 400, 3200));
        return;
    } else if (key == "temperature") {
        personality_.base_temperature = static_cast<int>(std::clamp<long long>(v, 0, 1000));
        return;
    } else if (key == "botmultipv") {
        personality_.bot_multipv = static_cast<int>(std::clamp<long long>(v, 1, 32));
        return;
    } else if (key == "botseed") {
        personality_.seed = static_cast<unsigned>(std::clamp<long long>(v, 0, 2147483647));
        reseed();
        return;
    } else {
        emit_error("setoption", "unknown option '" + name + "'");
        return;
    }
    searcher_.set_personality(personality_);
}

void UciEngine::cmd_go(const std::vector<std::string>& t) {
    SearchLimits lim;
    bool limited = false;
    for (std::size_t i = 1; i < t.size(); ++i) {
        const std::string k = lower(t[i]);
        if (k == "infinite") {
            lim.infinite = true;
        } else if (k == "searchmoves") {
            while (i + 1 < t.size()) {
                Move m = Move::NO_MOVE;
                try {
                    m = parse_uci_move(board_, t[i + 1]);
                } catch (...) {
                    break;
                }
                Movelist legal;
                movegen::legalmoves(legal, board_);
                if (std::find(legal.begin(), legal.end(), m) == legal.end()) break;
                lim.searchmoves.push_back(m);
                ++i;
            }
        } else if (k == "perft") {
            // `go perft N` is `divide N`; the depth token (if any) follows the command word.
            std::vector<std::string> pt(i + 1 < t.size() ? 2 : 1);
            pt[0] = "perft";
            if (pt.size() == 2) pt[1] = t[i + 1];
            cmd_perft(pt, true);
            return;
        } else if (k == "ponder") {
            lim.ponder = true;
        } else if (is_numeric_go_key(k)) {
            // A numeric keyword must be followed by an integer; anything else is an error, never a
            // search without the limit that was asked for. Unknown words are skipped on their own.
            long long v = 0;
            if (i + 1 >= t.size() || !parse_int(t[i + 1], v)) {
                emit_error("go", "expected an integer after '" + t[i] + "'");
                return;
            }
            ++i;
            if (k == "depth") {
                lim.depth = static_cast<int>(std::clamp<long long>(v, 1, Searcher::MAX_DEPTH));
                limited = true;
            } else if (k == "movetime") {
                lim.movetime = std::max<long long>(1, v);
                limited = true;
            } else if (k == "nodes") {
                lim.nodes = static_cast<std::uint64_t>(std::max<long long>(1, v));
                limited = true;
            } else if (k == "wtime") {
                lim.wtime = std::max<long long>(0, v);
                limited = true;
            } else if (k == "btime") {
                lim.btime = std::max<long long>(0, v);
                limited = true;
            } else if (k == "winc") {
                lim.winc = std::max<long long>(0, v);
            } else if (k == "binc") {
                lim.binc = std::max<long long>(0, v);
            } else if (k == "movestogo") {
                lim.movestogo = static_cast<int>(std::max<long long>(0, v));
            } else if (k == "multipv") {
                lim.multipv = static_cast<int>(std::clamp<long long>(v, 1, 64));
            } else if (k == "mate") {
                lim.depth = static_cast<int>(std::clamp<long long>(2 * v + 1, 1, Searcher::MAX_DEPTH));
                limited = true;
            }
        }
    }
    if (!limited) lim.infinite = true;
    lim.move_overhead = move_overhead_;
    if (lim.multipv == 1) lim.multipv = multipv_;
    const bool bot = personality_.bot_mode;
    if (bot && !lim.infinite && !lim.ponder && lim.searchmoves.empty() && play_book_move()) return;
    if (bot) lim.multipv = std::max(lim.multipv, personality_.bot_multipv);

    const Board root = board_;
    infinite_running_ = lim.infinite;
    ponder_running_ = lim.ponder;
    launch([this, lim, root, bot]() {
        auto on_info = [this](const SearchResult& r) {
            const std::int64_t ms = std::max<std::int64_t>(1, r.time_ms);
            for (std::size_t k = 0; k < r.lines.size(); ++k) {
                const RootLine& l = r.lines[k];
                std::string s = "info depth " + std::to_string(l.depth) + " seldepth " + std::to_string(l.seldepth) +
                                " multipv " + std::to_string(k + 1) + " score " + uci_score(l.score) + " nodes " +
                                std::to_string(r.nodes) + " nps " + std::to_string(r.nodes * 1000 / ms) + " hashfull " +
                                std::to_string(r.hashfull) + " time " + std::to_string(r.time_ms) + " pv";
                for (const Move& m : l.pv) s += " " + move_str(m);
                emit(s);
            }
        };
        SearchResult res = searcher_.search(root, lim, on_info);

        // UCI: in infinite mode bestmove waits for `stop`; while pondering it waits for `ponderhit` or `stop`.
        while ((lim.infinite || ponder_running_.load()) && !stop_requested_.load())
            std::this_thread::sleep_for(std::chrono::milliseconds(1));

        infinite_running_ = false;
        ponder_running_ = false;
        emit("info string search nodes " + std::to_string(res.nodes) + " aspiration_researches " +
             std::to_string(res.aspiration_researches));
        if (res.lines.empty()) {
            emit("bestmove 0000");
            return;
        }
        std::size_t chosen = 0;
        if (bot) {
            // One draw per bot move, also with a single candidate, so the stream matches the SDK's (§5.5).
            const double complexity = measure_complexity(searcher_.evaluator(), root, res).score;
            const double temp =
                effective_temperature(personality_.base_temperature, personality_.target_elo, complexity);
            const double cap = blunder_cap(personality_.target_elo, complexity);
            std::vector<int> scores;
            scores.reserve(res.lines.size());
            for (const auto& l : res.lines) scores.push_back(normalized_cp(l.score));
            const std::vector<double> weights = boltzmann_weights(scores, temp, cap);
            chosen = sample_index(weights, rng_.uniform());
            double sum = 0;
            for (double w : weights) sum += w;
            emit("info string bot personality " + personality_.name + " temperature " + fixed4_text(temp) +
                 " complexity " + fixed4_text(complexity) + " chosen " + move_str(res.lines[chosen].move) +
                 " probability " + fixed4_text(weights[chosen] / sum));
        }
        const RootLine& line = res.lines[chosen];
        std::string out = "bestmove " + move_str(line.move);
        if (line.pv.size() > 1) out += " ponder " + move_str(line.pv[1]);
        emit(out);
    });
}

}  // namespace regence
