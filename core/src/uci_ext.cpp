#include "uci_ext.hpp"

#include <algorithm>
#include <array>
#include <chrono>
#include <cctype>
#include <charconv>
#include <cmath>
#include <cstdio>
#include <iostream>
#include <iterator>
#include <optional>
#include <sstream>
#include <string_view>
#include <utility>

#include "diagnostics.hpp"
#include "evaluator.hpp"
#include "json.hpp"

namespace regence {

using namespace chess;

namespace {

std::vector<std::string> split(const std::string& line) {
    std::istringstream is(line);
    std::vector<std::string> out;
    std::string tok;
    while (is >> tok) out.push_back(tok);
    return out;
}

std::string lower(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return s;
}

std::string json_escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 2);
    for (char ch : s) {
        switch (ch) {
            case '"':
                out += "\\\"";
                break;
            case '\\':
                out += "\\\\";
                break;
            case '\n':
                out += "\\n";
                break;
            case '\r':
                out += "\\r";
                break;
            case '\t':
                out += "\\t";
                break;
            default:
                if (static_cast<unsigned char>(ch) < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", ch);
                    out += buf;
                } else {
                    out += ch;
                }
        }
    }
    return out;
}

std::string json_string(const std::string& s) { return "\"" + json_escape(s) + "\""; }

std::string fmt_double(double v) {
    char buf[32];
    std::snprintf(buf, sizeof(buf), "%.4f", v);
    return buf;
}

// Whole-string base-10 integer with an optional sign; false on junk or 64-bit overflow.
// std::from_chars instead of std::stoll: no exceptions, no locale, and no strtoll call
// (glibc >= 2.38 headers redirect it to __isoc23_strtoll, raising the minimum glibc of Linux builds).
// A move in UCI coordinate notation ("e2e4", "a7a8q"), or Move::NO_MOVE when `text` is not one.
// The format is checked before chess-library sees it: its Square parser does not reject letters
// outside a-h / digits outside 1-8 ("weighted" became an out-of-range square; found by fuzzing).
Move parse_uci_move(const Board& board, const std::string& text) {
    const auto file = [](char c) { return c >= 'a' && c <= 'h'; };
    const auto rank = [](char c) { return c >= '1' && c <= '8'; };
    const bool shape = (text.size() == 4 || text.size() == 5) && file(text[0]) && rank(text[1]) && file(text[2]) &&
                       rank(text[3]) &&
                       (text.size() == 4 || std::string_view("qrbn").find(text[4]) != std::string_view::npos);
    if (!shape) return Move::NO_MOVE;
    return uci::uciToMove(board, text);
}

// `text` as a legal move in UCI notation, or Move::NO_MOVE.
Move legal_uci_move(const Board& board, const std::string& text) {
    Move m = Move::NO_MOVE;
    try {
        m = parse_uci_move(board, text);
    } catch (...) {
        return Move::NO_MOVE;
    }
    if (m == Move::NO_MOVE) return m;
    Movelist legal;
    movegen::legalmoves(legal, board);
    return std::find(legal.begin(), legal.end(), m) == legal.end() ? Move::NO_MOVE : m;
}

// SAN without what does not identify the move: check marks, annotation glyphs, "e.p.", the '=' of a promotion and
// the zero-for-O castling spelling ("0-0" -> "O-O").
std::string san_key(std::string_view san) {
    std::string s(san);
    if (s.size() >= 4 && s.compare(s.size() - 4, 4, "e.p.") == 0) s.resize(s.size() - 4);
    while (!s.empty() && std::string_view("+#!?").find(s.back()) != std::string_view::npos) s.pop_back();
    if (s == "0-0") s = "O-O";
    if (s == "0-0-0") s = "O-O-O";
    std::erase(s, '=');
    return s;
}

// `text` in SAN, matched against the SAN of every legal move (no SAN parser sees the input). The generated SAN is
// minimally disambiguated, so at most one move matches; an under-disambiguated "Nd2" matches none.
Move legal_san_move(const Board& board, const std::string& text) {
    const std::string key = san_key(text);
    if (key.empty()) return Move::NO_MOVE;
    Movelist legal;
    movegen::legalmoves(legal, board);
    for (const Move& m : legal) {
        if (san_key(uci::moveToSan(board, m)) == key) return m;
    }
    return Move::NO_MOVE;
}

// `outcome` of `replay` (§6.2) for the final position.
std::string outcome_json(const Board& b) {
    switch (b.isGameOver().first) {
        case GameResultReason::CHECKMATE:
            return "\"checkmate\"";
        case GameResultReason::STALEMATE:
            return "\"stalemate\"";
        case GameResultReason::INSUFFICIENT_MATERIAL:
            return "\"insufficient_material\"";
        case GameResultReason::FIFTY_MOVE_RULE:
            return "\"fifty_moves\"";
        case GameResultReason::THREEFOLD_REPETITION:
            return "\"threefold_repetition\"";
        default:
            return "null";
    }
}

// The switches of SearchFeatures by name (ARCHITECTURE.md §4, "Feature switches").
constexpr std::pair<std::string_view, bool SearchFeatures::*> FEATURE_SWITCHES[] = {
    {"rfp", &SearchFeatures::rfp},
    {"nmp", &SearchFeatures::nmp},
    {"iir", &SearchFeatures::iir},
    {"se", &SearchFeatures::se},
    {"lmp", &SearchFeatures::lmp},
    {"futility", &SearchFeatures::futility},
    {"see_pruning", &SearchFeatures::see_pruning},
    {"lmr", &SearchFeatures::lmr},
    {"correction", &SearchFeatures::correction},
    {"aspiration", &SearchFeatures::aspiration},
};

// Applies a SearchFeatures value ("all,-nmp,+se", ...) to `f`; false with `err` on the first bad token (`f` is then
// unchanged).
bool parse_search_features(const std::string& value, SearchFeatures& f, std::string& err) {
    SearchFeatures next = f;
    std::size_t pos = 0;
    while (true) {
        const std::size_t comma = value.find(',', pos);
        const std::string token =
            lower(value.substr(pos, comma == std::string::npos ? std::string::npos : comma - pos));
        if (token == "all" || token == "none") {
            for (const auto& sw : FEATURE_SWITCHES) next.*(sw.second) = token == "all";
        } else {
            const bool on = token.empty() || token[0] != '-';
            const std::string_view name =
                !token.empty() && (token[0] == '-' || token[0] == '+') ? std::string_view(token).substr(1) : token;
            bool found = false;
            for (const auto& sw : FEATURE_SWITCHES) {
                if (sw.first != name) continue;
                next.*(sw.second) = on;
                found = true;
            }
            if (!found) {
                err = "unknown switch '" + token + "' (all, none, [+|-]rfp|nmp|iir|se|lmp|futility|see_pruning|lmr|" +
                      "correction|aspiration)";
                return false;
            }
        }
        if (comma == std::string::npos) break;
        pos = comma + 1;
    }
    f = next;
    return true;
}

std::string search_features_text(const SearchFeatures& f) {
    std::string out;
    for (const auto& sw : FEATURE_SWITCHES) {
        if (!(f.*(sw.second))) continue;
        if (!out.empty()) out += ' ';
        out += sw.first;
    }
    return out.empty() ? "none" : out;
}

// `go` keywords that take an integer argument.
bool is_numeric_go_key(const std::string& k) {
    static const char* const keys[] = {"depth", "movetime", "nodes",     "wtime",   "btime",
                                       "winc",  "binc",     "movestogo", "multipv", "mate"};
    return std::find(std::begin(keys), std::end(keys), k) != std::end(keys);
}

// True when the FEN's castling field (third field) uses only K, Q, k, q or '-'.
bool standard_castling_field(const std::string& fen) {
    const auto fields = split(fen);
    if (fields.size() < 3) return true;  // setFen reports the malformed FEN
    return fields[2].find_first_not_of("KQkq-") == std::string::npos;
}

// True when the FEN's piece placement has exactly 8 ranks of exactly 8 squares, made of piece letters and
// the digits 1-8, with one king per side. chess-library accepts "Pp7" (9 squares) or 9 ranks and silently
// shifts the pieces (found by fuzzing), and setFen itself needs both kings: it looks up the king square
// while setting up, which is undefined for a side without a king (an assertion in Debug builds).
bool fen_placement_well_formed(const std::string& fen) {
    const auto fields = split(fen);
    if (fields.empty()) return false;
    int ranks = 1, squares = 0, white_kings = 0, black_kings = 0;
    for (const char c : fields[0]) {
        white_kings += c == 'K';
        black_kings += c == 'k';
        if (c == '/') {
            if (squares != 8) return false;
            ++ranks;
            squares = 0;
        } else if (c >= '1' && c <= '8') {
            squares += c - '0';
        } else if (std::string_view("pnbrqkPNBRQK").find(c) != std::string_view::npos) {
            ++squares;
        } else {
            return false;
        }
        if (squares > 8) return false;
    }
    return ranks == 8 && squares == 8 && white_kings == 1 && black_kings == 1;
}

// A position that can arise in a game as far as search depends on it: one king each, the side that just
// moved is not in check (so the kings never touch), and no pawn on the first or last rank. Search on a
// position with touching kings crashed (move generation lets a king capture a king; found by fuzzing).
bool position_legal(const Board& b) {
    if (b.pieces(PieceType::KING, Color::WHITE).count() != 1 || b.pieces(PieceType::KING, Color::BLACK).count() != 1)
        return false;
    const Color mover = b.sideToMove();
    if (b.isAttacked(b.kingSq(~mover), mover)) return false;
    constexpr std::uint64_t back_ranks = 0xFF000000000000FFULL;
    return (b.pieces(PieceType::PAWN).getBits() & back_ranks) == 0;
}

// An en passant square must be one the opponent's last double pawn push could have left: on the mover's sixth rank,
// empty, with an enemy pawn in front of it and an empty square behind it. chess-library keeps other squares and then
// generates a capture that removes whatever stands in front (an assertion in makeMove, found by fuzzing).
bool en_passant_consistent(const Board& b) {
    const Square ep = b.enpassantSq();
    if (ep == Square::NO_SQ) return true;
    const Color mover = b.sideToMove();
    const int up = mover == Color::WHITE ? 8 : -8;  // towards the opponent
    const Rank sixth = mover == Color::WHITE ? Rank::RANK_6 : Rank::RANK_3;
    if (ep.rank() != sixth) return false;
    const Square pushed(ep.index() - up);  // where the opponent's pawn stands now
    const Square origin(ep.index() + up);  // where it came from
    return b.at(ep) == Piece::NONE && b.at(origin) == Piece::NONE && b.at(pushed) == Piece(PieceType::PAWN, ~mover);
}

// True when the castling field uses only the letters of standard FEN, X-FEN and Shredder-FEN.
bool castling_field_charset(const std::string& fen) {
    const auto fields = split(fen);
    if (fields.size() < 3) return true;
    return fields[2].find_first_not_of("KQkqABCDEFGHabcdefgh-") == std::string::npos;
}

// Every castling right needs its king on the back rank and an own rook on the right's file (chess-library
// derives the side from where that rook stands); in standard chess the king must be on the e-file and
// the rook on the a- or h-file. chess-library accepts rights without them: move generation then indexes its tables with an
// invalid file (an out-of-bounds read found by fuzzing a Chess960 FEN), or, with the king on f1 in
// standard chess, emits a castling move written "f1g1" next to the ordinary king move f1g1.
bool castling_rights_consistent(const Board& b, bool chess960) {
    using Side = Board::CastlingRights::Side;
    const auto rights = b.castlingRights();
    for (const Color c : {Color::WHITE, Color::BLACK}) {
        const Rank back = c == Color::WHITE ? Rank::RANK_1 : Rank::RANK_8;
        const Square king = b.kingSq(c);
        for (const Side side : {Side::KING_SIDE, Side::QUEEN_SIDE}) {
            if (!rights.has(c, side)) continue;
            const File file = rights.getRookFile(c, side);
            if (file == File::NO_FILE || king.rank() != back) return false;
            if (b.at(Square(file, back)) != Piece(PieceType::ROOK, c)) return false;
            if (!chess960 &&
                (king.file() != File::FILE_E || file != (side == Side::KING_SIDE ? File::FILE_H : File::FILE_A)))
                return false;
        }
    }
    return true;
}

bool parse_int(const std::string& s, long long& out) {
    const char* first = s.data();
    const char* const last = s.data() + s.size();
    if (first != last && *first == '+') {  // std::stoll accepted a leading '+'; keep that
        ++first;
        if (first == last || *first < '0' || *first > '9') return false;  // reject "+", "++5", "+-5"
    }
    const auto [ptr, ec] = std::from_chars(first, last, out);
    return ec == std::errc() && ptr == last;
}

std::string score_json(int score) {
    if (is_mate_score(score)) {
        const int m = mate_in_moves(score);
        return "\"score_cp\":" + std::to_string(m > 0 ? 10000 - m : -10000 - m) + ",\"mate\":" + std::to_string(m);
    }
    return "\"score_cp\":" + std::to_string(score) + ",\"mate\":null";
}

std::string uci_score(int score) {
    if (is_mate_score(score)) return "mate " + std::to_string(mate_in_moves(score));
    return "cp " + std::to_string(score);
}

// Parses "depth N", "movetime MS", "nodes N", "multipv K" style limits.
bool parse_limits(const std::vector<std::string>& t, std::size_t start, SearchLimits& lim, bool& traces,
                  std::string& err) {
    for (std::size_t i = start; i < t.size(); ++i) {
        const std::string k = lower(t[i]);
        if (k == "traces") {
            traces = true;
            continue;
        }
        if (i + 1 >= t.size()) {
            err = "missing value for '" + k + "'";
            return false;
        }
        long long v = 0;
        if (!parse_int(t[i + 1], v) || v < 0) {
            err = "invalid value for '" + k + "': " + t[i + 1];
            return false;
        }
        if (k == "depth")
            lim.depth = static_cast<int>(std::min<long long>(v, Searcher::MAX_DEPTH));
        else if (k == "movetime")
            lim.movetime = v;
        else if (k == "nodes")
            lim.nodes = static_cast<std::uint64_t>(v);
        else if (k == "multipv")
            lim.multipv = static_cast<int>(std::clamp<long long>(v, 1, 64));
        else {
            err = "unknown parameter '" + k + "'";
            return false;
        }
        ++i;
    }
    return true;
}

}  // namespace

// ---------------------------------------------------------------------------
// Shared helpers
// ---------------------------------------------------------------------------
std::uint64_t perft(Board& board, int depth) {
    Movelist moves;
    movegen::legalmoves(moves, board);
    if (depth <= 1) return depth == 1 ? moves.size() : 1;
    std::uint64_t n = 0;
    for (const Move& m : moves) {
        board.makeMove(m);
        n += perft(board, depth - 1);
        board.unmakeMove(m);
    }
    return n;
}

int normalized_cp(int score) {
    if (is_mate_score(score)) {
        const int m = std::min(std::abs(mate_in_moves(score)), 100);
        return score > 0 ? 2000 - m : -2000 + m;
    }
    return std::clamp(score, -1900, 1900);
}

double complexity_score(int legal_moves, int captures, int checks, bool in_check, int hanging, int king_attack_units,
                        int best_gap_cp, bool has_gap) {
    const double tau = std::min(1.0, (captures + checks) / 8.0);
    const double h = std::min(1.0, hanging / 2.0);
    const double kappa = std::min(1.0, std::max(0, king_attack_units) / 30.0);
    const double chi = in_check ? 1.0 : 0.0;
    const double g = has_gap ? std::min(1.0, std::max(0, best_gap_cp) / 300.0) : 0.0;
    const double b = std::min(1.0, legal_moves / 40.0);
    const double c = 0.25 * tau + 0.20 * h + 0.15 * kappa + 0.10 * chi + 0.25 * g + 0.05 * b;
    return std::clamp(c, 0.0, 1.0);
}

// ---------------------------------------------------------------------------
// UciEngine
// ---------------------------------------------------------------------------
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
    std::lock_guard<std::mutex> lock(out_mutex_);
    std::cout << line << '\n' << std::flush;
}

void UciEngine::emit_error(const std::string& command, const std::string& message) {
    emit("error {\"command\":" + json_string(command) + ",\"message\":" + json_string(message) + "}");
}

void UciEngine::wait_search() {
    if (worker_.joinable()) worker_.join();
}

void UciEngine::launch(std::function<void()> job) {
    wait_search();
    stop_requested_ = false;
    searcher_.reset_stop();
    worker_ = std::thread(std::move(job));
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
            emit("protocol {\"version\":" + std::to_string(PROTOCOL_VERSION) + "}");
        }
    } else if (cmd == "allocs") {
        emit("allocs {\"count\":" + std::to_string(allocation_count()) + "}");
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

// Reads `startpos` or `fen <FEN>` from t[i...] into `b` (validated like `position`, §6.1) and leaves `i` on the
// token after it. Emits `error {"command":<command>}` and returns false on a bad start position.
bool UciEngine::read_start_position(const std::vector<std::string>& t, const char* command, std::size_t& i, Board& b) {
    if (t.size() <= i) {
        emit_error(command, "expected 'startpos' or 'fen'");
        return false;
    }
    b.set960(chess960_);
    if (lower(t[i]) == "startpos") {
        b = Board(constants::STARTPOS, chess960_);
        ++i;
        return true;
    }
    if (lower(t[i]) != "fen") {
        emit_error(command, "expected 'startpos' or 'fen'");
        return false;
    }
    std::string fen;
    ++i;
    while (i < t.size() && lower(t[i]) != "moves") {
        if (!fen.empty()) fen += ' ';
        fen += t[i++];
    }
    if (fen.empty() || !fen_placement_well_formed(fen) || !castling_field_charset(fen) || !b.setFen(fen) ||
        !position_legal(b)) {
        emit_error(command, "invalid FEN: " + fen);
        return false;
    }
    if (!chess960_ && !standard_castling_field(fen)) {
        emit_error(command, "invalid FEN: castling rights in Shredder/X-FEN form need UCI_Chess960: " + fen);
        return false;
    }
    if (!castling_rights_consistent(b, chess960_)) {
        emit_error(command, "invalid FEN: a castling right has no king or rook in place: " + fen);
        return false;
    }
    if (!en_passant_consistent(b)) {
        emit_error(command, "invalid FEN: the en passant square does not follow a double pawn push: " + fen);
        return false;
    }
    return true;
}

void UciEngine::cmd_position(const std::vector<std::string>& t) {
    std::size_t i = 1;
    Board b;
    if (!read_start_position(t, "position", i, b)) return;
    if (i < t.size() && lower(t[i]) == "moves") {
        for (++i; i < t.size(); ++i) {
            const Move m = legal_uci_move(b, t[i]);
            if (m == Move::NO_MOVE) {
                emit_error("position", "illegal move: " + t[i]);
                return;
            }
            b.makeMove(m);
        }
    }
    board_ = std::move(b);
}

void UciEngine::cmd_replay(const std::vector<std::string>& t) {
    std::size_t i = 1;
    const bool with_quiet = t.size() > 1 && lower(t[1]) == "quiet";
    if (with_quiet) ++i;
    Board b;
    if (!read_start_position(t, "replay", i, b)) return;
    // The quiet filter always uses the neutral evaluation (like coaching); the personality is restored below.
    const Personality saved = searcher_.personality();
    if (with_quiet) searcher_.set_personality(Personality{});
    std::string out = "replay {\"fen\":" + json_string(b.getFen()) + ",\"plies\":[";
    if (i < t.size() && lower(t[i]) == "moves") {
        int ply = 0;
        for (++i; i < t.size(); ++i) {
            ++ply;
            Move m = legal_uci_move(b, t[i]);
            if (m == Move::NO_MOVE) m = legal_san_move(b, t[i]);
            if (m == Move::NO_MOVE) {
                if (with_quiet) searcher_.set_personality(saved);
                emit_error("replay", "ply " + std::to_string(ply) + ": illegal move " + t[i]);
                return;
            }
            const std::string san = uci::moveToSan(b, m);
            b.makeMove(m);
            const bool check = b.inCheck();
            if (ply > 1) out += ',';
            out += "{\"uci\":" + json_string(move_str(m)) + ",\"san\":" + json_string(san) +
                   ",\"fen\":" + json_string(b.getFen()) + ",\"check\":" + (check ? "true" : "false");
            if (with_quiet) {
                const bool quiet = !check && searcher_.quiescence_line(b).empty();
                out += std::string(",\"quiet\":") + (quiet ? "true" : "false");
            }
            out += '}';
        }
    }
    if (with_quiet) searcher_.set_personality(saved);
    out += "],\"outcome\":" + outcome_json(b) + "}";
    emit(out);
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
            std::vector<std::string> pt = {"perft"};
            if (i + 1 < t.size()) pt.push_back(t[i + 1]);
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
            double complexity = 0.0;
            (void)complexity_json(root, res, complexity);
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
            emit("info string bot personality " + personality_.name + " temperature " + fmt_double(temp) +
                 " complexity " + fmt_double(complexity) + " chosen " + move_str(res.lines[chosen].move) +
                 " probability " + fmt_double(weights[chosen] / sum));
        }
        const RootLine& line = res.lines[chosen];
        std::string out = "bestmove " + move_str(line.move);
        if (line.pv.size() > 1) out += " ponder " + move_str(line.pv[1]);
        emit(out);
    });
}

bool UciEngine::play_book_move() {
    if (!book_.loaded()) return false;
    wait_search();  // the previous search has printed its bestmove before this one
    const int band = book_.band_of(personality_.target_elo);
    const std::vector<BookMove> moves = book_.moves(board_, band);
    if (moves.empty()) return false;
    std::vector<double> weights;
    std::uint64_t total = 0;
    for (const BookMove& m : moves) {
        weights.push_back(static_cast<double>(m.count));
        total += m.count;
    }
    const BookMove& chosen = moves[sample_index(weights, rng_.uniform())];
    emit("info string book move " + move_str(chosen.move) + " count " + std::to_string(chosen.count) + " of " +
         std::to_string(total) + " band " + std::to_string(book_.bounds()[static_cast<std::size_t>(band)]));
    emit("bestmove " + move_str(chosen.move));
    return true;
}

void UciEngine::cmd_book(const std::vector<std::string>& t) {
    // book [elo N]: the book moves of the current position for the band of N (default TargetElo).
    int elo = personality_.target_elo;
    for (std::size_t i = 1; i < t.size(); ++i) {
        long long v = 0;
        if (lower(t[i]) != "elo" || i + 1 >= t.size() || !parse_int(t[i + 1], v)) {
            emit_error("book", "usage: book [elo <n>]");
            return;
        }
        elo = static_cast<int>(std::clamp<long long>(v, -1'000'000, 1'000'000));
        ++i;
    }
    if (!book_.loaded()) {
        emit("book {\"loaded\":false,\"band\":null,\"total\":0,\"moves\":[]}");
        return;
    }
    const int band = book_.band_of(elo);
    std::uint64_t total = 0;
    std::string list;
    for (const BookMove& m : book_.moves(board_, band)) {
        if (!list.empty()) list += ',';
        list += "{\"move\":" + json_string(move_str(m.move)) +
                ",\"san\":" + json_string(uci::moveToSan(board_, m.move)) + ",\"count\":" + std::to_string(m.count) +
                "}";
        total += m.count;
    }
    emit("book {\"loaded\":true,\"band\":" + std::to_string(book_.bounds()[static_cast<std::size_t>(band)]) +
         ",\"total\":" + std::to_string(total) + ",\"moves\":[" + list + "]}");
}

namespace {

template <typename T> bool parse_number(const std::string& s, T& out) {
    const char* end = s.data() + s.size();
    const auto [ptr, ec] = std::from_chars(s.data(), end, out);
    return ec == std::errc() && ptr == end;
}

std::string fmt_exact(double v) {
    std::array<char, 32> buf{};
    const int n = std::snprintf(buf.data(), buf.size(), "%.17g", v);
    return {buf.data(), static_cast<std::size_t>(n)};
}

}  // namespace

void UciEngine::cmd_bot_sample(const std::vector<std::string>& t) {
    // bot_sample seed <s> draws <n> (weights <w>... | elo <e> temperature <t0> complexity <c> scores <E>...)
    static constexpr const char* usage =
        "usage: bot_sample seed <0..2^64-1> draws <1..1000> (weights <w>... | elo <e> temperature <t0> complexity "
        "<0..1> scores <E>...)";
    static constexpr std::size_t MAX_ITEMS = 256;
    static constexpr long long MAX_DRAWS = 1000;
    std::uint64_t seed = 0;
    long long draws = 0;
    if (t.size() < 6 || lower(t[1]) != "seed" || !parse_number(t[2], seed) || lower(t[3]) != "draws" ||
        !parse_int(t[4], draws) || draws < 1 || draws > MAX_DRAWS) {
        emit_error("bot_sample", usage);
        return;
    }
    std::vector<double> weights;
    std::size_t i = 5;
    if (lower(t[i]) == "weights") {
        for (++i; i < t.size(); ++i) {
            double w = 0.0;
            if (!parse_number(t[i], w) || !std::isfinite(w) || w < 0.0) {
                emit_error("bot_sample", "weights must be finite and >= 0");
                return;
            }
            weights.push_back(w);
        }
    } else {
        long long elo = 0;
        long long t0 = 0;
        double complexity = 0.0;
        if (t.size() < 13 || lower(t[5]) != "elo" || !parse_int(t[6], elo) || elo < 400 || elo > 3200 ||
            lower(t[7]) != "temperature" || !parse_int(t[8], t0) || t0 < 0 || t0 > 1000 ||
            lower(t[9]) != "complexity" || !parse_number(t[10], complexity) ||
            !(complexity >= 0.0 && complexity <= 1.0) || lower(t[11]) != "scores") {
            emit_error("bot_sample", usage);
            return;
        }
        std::vector<int> scores;
        for (i = 12; i < t.size(); ++i) {
            long long v = 0;
            if (!parse_int(t[i], v) || v < -2000 || v > 2000) {
                emit_error("bot_sample", "scores must be integers in [-2000, 2000]");
                return;
            }
            scores.push_back(static_cast<int>(v));
        }
        weights =
            boltzmann_weights(scores, effective_temperature(static_cast<int>(t0), static_cast<int>(elo), complexity),
                              blunder_cap(static_cast<int>(elo), complexity));
    }
    if (weights.empty() || weights.size() > MAX_ITEMS ||
        std::none_of(weights.begin(), weights.end(), [](double w) { return w > 0.0; })) {
        emit_error("bot_sample", "1..256 weights or scores are required, at least one weight positive");
        return;
    }
    BotRng rng(seed);
    std::string w_json;
    for (const double w : weights) w_json += (w_json.empty() ? "" : ",") + fmt_exact(w);
    std::string d_json;
    for (long long k = 0; k < draws; ++k) {
        const double u = rng.uniform();
        d_json += std::string(d_json.empty() ? "" : ",") + "{\"u\":" + fmt_exact(u) +
                  ",\"choice\":" + std::to_string(sample_index(weights, u)) + "}";
    }
    emit("bot_sample {\"weights\":[" + w_json + "],\"draws\":[" + d_json + "]}");
}

std::string UciEngine::line_json(const Board& root, const RootLine& line, bool with_traces) const {
    std::string s = "{\"move\":" + json_string(move_str(line.move)) +
                    ",\"san\":" + json_string(uci::moveToSan(root, line.move)) + "," + score_json(line.score) +
                    ",\"normalized_cp\":" + std::to_string(normalized_cp(line.score)) +
                    ",\"depth\":" + std::to_string(line.depth) + ",\"pv\":[";
    Board b = root;
    std::string san;
    for (std::size_t i = 0; i < line.pv.size(); ++i) {
        if (i) {
            s += ',';
            san += ',';
        }
        s += json_string(move_str(line.pv[i]));
        san += json_string(uci::moveToSan(b, line.pv[i]));
        b.makeMove(line.pv[i]);
    }
    s += "],\"pv_san\":[" + san + "]";
    if (with_traces) {
        Board after = root;
        after.makeMove(line.move);
        s += ",\"static_trace\":" + searcher_.evaluator().trace(after).to_json(after.getFen());
        s += ",\"leaf_trace\":" + searcher_.evaluator().trace(b).to_json(b.getFen());
    }
    s += '}';
    return s;
}

std::string UciEngine::complexity_json(const Board& root, const SearchResult& res, double& complexity_out) const {
    Movelist legal;
    movegen::legalmoves(legal, root);
    int captures = 0, checks = 0;
    for (const Move& m : legal) {
        if (root.isCapture(m)) ++captures;
        if (root.givesCheck(m) != CheckType::NO_CHECK) ++checks;
    }
    const EvalTrace tr = searcher_.evaluator().trace(root);
    const int hanging = tr.features[F_HANGING][0] + tr.features[F_HANGING][1];
    const int attack_units = std::max(tr.features[F_KING_ATTACK_UNITS][0], tr.features[F_KING_ATTACK_UNITS][1]);
    const bool has_gap = res.lines.size() >= 2;
    const int gap = has_gap ? normalized_cp(res.lines[0].score) - normalized_cp(res.lines[1].score) : 0;
    const bool in_check = root.inCheck();
    complexity_out = complexity_score(static_cast<int>(legal.size()), captures, checks, in_check, hanging, attack_units,
                                      gap, has_gap);
    return "{\"legal_moves\":" + std::to_string(legal.size()) + ",\"captures\":" + std::to_string(captures) +
           ",\"checks\":" + std::to_string(checks) + ",\"in_check\":" + (in_check ? "true" : "false") +
           ",\"hanging\":" + std::to_string(hanging) + ",\"king_attack_units\":" + std::to_string(attack_units) +
           ",\"best_gap_cp\":" + (has_gap ? std::to_string(gap) : "null") + ",\"score\":" + fmt_double(complexity_out) +
           "}";
}

void UciEngine::cmd_analyse(const std::vector<std::string>& t) {
    SearchLimits lim;
    bool traces = false;
    std::string err;
    lim.multipv = multipv_;
    if (!parse_limits(t, 1, lim, traces, err)) {
        emit_error("analyse", err);
        return;
    }
    if (lim.depth == 0 && lim.movetime == 0 && lim.nodes == 0) lim.depth = 8;

    const Board root = board_;
    launch([this, lim, root, traces]() {
        const SearchResult res = searcher_.search(root, lim);
        double complexity = 0.0;
        const std::string cx = complexity_json(root, res, complexity);
        std::string s =
            "analysis {\"fen\":" + json_string(root.getFen()) + ",\"side_to_move\":\"" +
            (root.sideToMove() == Color::WHITE ? "white" : "black") +
            "\",\"personality\":" + json_string(personality_.name) + ",\"depth\":" + std::to_string(res.depth) +
            ",\"seldepth\":" + std::to_string(res.seldepth) + ",\"nodes\":" + std::to_string(res.nodes) +
            ",\"time_ms\":" + std::to_string(res.time_ms) + ",\"complexity\":" + cx +
            ",\"root_trace\":" + searcher_.evaluator().trace(root).to_json(root.getFen()) + ",\"candidates\":[";
        for (std::size_t i = 0; i < res.lines.size(); ++i) {
            if (i) s += ',';
            s += line_json(root, res.lines[i], traces);
        }
        s += "]}";
        emit(s);
    });
}

void UciEngine::cmd_explain(const std::vector<std::string>& t) {
    if (t.size() < 2) {
        emit_error("explain", "usage: explain <uci-move> [depth N] [movetime MS]");
        return;
    }
    Move user = Move::NO_MOVE;
    try {
        user = parse_uci_move(board_, t[1]);
    } catch (...) {
        user = Move::NO_MOVE;
    }
    Movelist legal;
    movegen::legalmoves(legal, board_);
    if (user == Move::NO_MOVE || std::find(legal.begin(), legal.end(), user) == legal.end()) {
        emit_error("explain", "illegal move: " + t[1]);
        return;
    }
    SearchLimits lim;
    bool traces = true;
    std::string err;
    if (!parse_limits(t, 2, lim, traces, err)) {
        emit_error("explain", err);
        return;
    }
    if (lim.depth == 0 && lim.movetime == 0 && lim.nodes == 0) lim.depth = 8;
    lim.multipv = 1;

    const Board root = board_;
    launch([this, lim, root, user, legal_count = legal.size()]() {
        // Coaching is objective: search with the neutral personality.
        const Personality saved = searcher_.personality();
        searcher_.set_personality(Personality{});

        const SearchResult best_res = searcher_.search(root, lim);
        RootLine best = best_res.lines.front();
        RootLine user_line;
        if (best.move == user) {
            user_line = best;
        } else {
            SearchLimits ul = lim;
            ul.searchmoves = {user};
            const SearchResult ur = searcher_.search(root, ul);
            user_line = ur.lines.front();
            // A deeper look at the user's move can reveal it is actually best.
            if (user_line.score > best.score) best = user_line;
        }
        searcher_.set_personality(saved);

        const int delta = std::max(0, normalized_cp(best.score) - normalized_cp(user_line.score));
        const std::string s =
            "explain {\"fen\":" + json_string(root.getFen()) + ",\"side_to_move\":\"" +
            (root.sideToMove() == Color::WHITE ? "white" : "black") + "\",\"depth\":" + std::to_string(best_res.depth) +
            ",\"legal_moves\":" + std::to_string(legal_count) +
            ",\"is_best\":" + (best.move == user ? "true" : "false") + ",\"delta_cp\":" + std::to_string(delta) +
            ",\"root_trace\":" + searcher_.evaluator().trace(root).to_json(root.getFen()) +
            ",\"best\":" + line_json(root, best, true) + ",\"user\":" + line_json(root, user_line, true) + "}";
        emit(s);
    });
}

Board UciEngine::quiet_leaf(const Board& root, const std::vector<Move>& pv) {
    Board b = root;
    for (const Move& m : pv) b.makeMove(m);
    for (const Move& m : searcher_.quiescence_line(b)) b.makeMove(m);
    return b;
}

void UciEngine::cmd_analyze_move(const std::vector<std::string>& t) {
    // analyze_move move <uci> [depth N] [multipv K] [movetime MS]
    std::string move_text;
    bool has_move = false;
    SearchLimits lim;
    int requested_multipv = 1;
    for (std::size_t i = 1; i < t.size(); i += 2) {
        const std::string k = lower(t[i]);
        if (k != "move" && k != "depth" && k != "multipv" && k != "movetime") {
            emit_error("analyze_move", "unknown parameter '" + t[i] +
                                           "' (usage: analyze_move move <uci> [depth N] [multipv K] [movetime MS])");
            return;
        }
        if (i + 1 >= t.size()) {
            emit_error("analyze_move", "missing value for '" + k + "'");
            return;
        }
        if (k == "move") {
            move_text = t[i + 1];
            has_move = true;
            continue;
        }
        long long v = 0;
        if (!parse_int(t[i + 1], v) || v < 1) {
            emit_error("analyze_move", "'" + k + "' must be a positive integer, got " + t[i + 1]);
            return;
        }
        if (k == "depth")
            lim.depth = static_cast<int>(std::min<long long>(v, Searcher::MAX_DEPTH));
        else if (k == "multipv")
            requested_multipv = static_cast<int>(std::min<long long>(v, 64));
        else
            lim.movetime = v;
    }
    if (!has_move) {
        emit_error("analyze_move", "missing 'move <uci>' (usage: analyze_move move <uci> [depth N] [multipv K])");
        return;
    }
    Movelist legal;
    movegen::legalmoves(legal, board_);
    if (legal.empty()) {
        emit_error("analyze_move", "no legal moves in this position");
        return;
    }
    Move played = Move::NO_MOVE;
    try {
        played = parse_uci_move(board_, move_text);
    } catch (...) {
        played = Move::NO_MOVE;
    }
    if (played == Move::NO_MOVE || std::find(legal.begin(), legal.end(), played) == legal.end()) {
        emit_error("analyze_move", "illegal move: " + move_text);
        return;
    }
    if (lim.depth == 0 && lim.movetime == 0) lim.depth = 10;
    lim.multipv = std::min(requested_multipv, static_cast<int>(legal.size()));

    const Board root = board_;
    launch([this, lim, root, played, legal_count = legal.size()]() {
        const auto started = std::chrono::steady_clock::now();
        // Coaching is objective: search with the neutral personality, restore it afterwards.
        const Personality saved = searcher_.personality();
        searcher_.set_personality(Personality{});

        const SearchResult res = searcher_.search(root, lim);
        if (res.lines.empty()) {
            searcher_.set_personality(saved);
            emit_error("analyze_move", "search produced no result");
            return;
        }
        std::uint64_t nodes = res.nodes;
        RootLine best = res.lines.front();
        RootLine played_line = best;
        if (best.move != played) {
            SearchLimits forced = lim;
            forced.multipv = 1;
            forced.searchmoves = {played};
            const SearchResult fr = searcher_.search(root, forced);
            nodes += fr.nodes;
            played_line = fr.lines.front();
            // A dedicated search can show that the played move is in fact the best.
            if (played_line.score > best.score) best = played_line;
        }
        const auto time_ms =
            std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - started).count();
        const bool is_best = best.move == played;

        const Board best_leaf = quiet_leaf(root, best.pv);
        const Board played_leaf = is_best ? best_leaf : quiet_leaf(root, played_line.pv);
        searcher_.set_personality(saved);

        const EvalTrace best_tr = searcher_.evaluator().trace(best_leaf);
        const EvalTrace played_tr = searcher_.evaluator().trace(played_leaf);
        const bool white = root.sideToMove() == Color::WHITE;
        const int sigma = white ? 1 : -1;
        std::string delta = std::string("{\"perspective\":\"") + (white ? "white" : "black") +
                            "\",\"total\":" + std::to_string(sigma * (played_tr.total - best_tr.total)) +
                            ",\"terms\":{";
        for (int term = 0; term < TERM_NB; ++term) {
            if (term) delta += ',';
            delta +=
                json_string(TERM_NAMES[term]) + ":" + std::to_string(sigma * (played_tr.cp[term] - best_tr.cp[term]));
        }
        delta += "}}";

        double complexity = 0.0;
        const std::string cx = complexity_json(root, res, complexity);
        const int delta_cp = std::max(0, normalized_cp(best.score) - normalized_cp(played_line.score));
        std::string s = "analyze_move {\"fen\":" + json_string(root.getFen()) + ",\"side_to_move\":\"" +
                        (white ? "white" : "black") + "\",\"move\":" + json_string(move_str(played)) +
                        ",\"depth\":" + std::to_string(res.depth) + ",\"multipv\":" + std::to_string(res.lines.size()) +
                        ",\"legal_moves\":" + std::to_string(legal_count) + ",\"nodes\":" + std::to_string(nodes) +
                        ",\"time_ms\":" + std::to_string(time_ms) + ",\"is_best\":" + (is_best ? "true" : "false") +
                        ",\"delta_cp\":" + std::to_string(delta_cp) + ",\"best\":" + line_json(root, best, false) +
                        ",\"played\":" + line_json(root, played_line, false) + ",\"candidates\":[";
        for (std::size_t i = 0; i < res.lines.size(); ++i) {
            if (i) s += ',';
            s += line_json(root, res.lines[i], false);
        }
        s += "],\"complexity\":" + cx + ",\"root_trace\":" + searcher_.evaluator().trace(root).to_json(root.getFen()) +
             ",\"best_leaf_trace\":" + best_tr.to_json(best_leaf.getFen()) +
             ",\"played_leaf_trace\":" + played_tr.to_json(played_leaf.getFen()) + ",\"delta_trace\":" + delta + "}";
        emit(s);
    });
}

std::string UciEngine::personality_json() const {
    const Personality& p = personality_;
    std::string s = "{\"name\":" + json_string(p.name) + ",\"weights\":{";
    for (int term = 0; term < TERM_NB; ++term) {
        if (term) s += ',';
        s += json_string(TERM_NAMES[term]) + ":" + std::to_string(p.weights[term]);
    }
    s += "},\"ks_own\":" + std::to_string(p.caution) + ",\"ks_enemy\":" + std::to_string(p.aggression) +
         ",\"contempt\":" + std::to_string(p.contempt) + ",\"bot\":{\"enabled\":" + (p.bot_mode ? "true" : "false") +
         ",\"target_elo\":" + std::to_string(p.target_elo) + ",\"temperature\":" + std::to_string(p.base_temperature) +
         ",\"multipv\":" + std::to_string(p.bot_multipv) + ",\"seed\":" + std::to_string(p.seed) + "}}";
    return s;
}

namespace {

// Reads an integer field in [lo, hi]; on failure sets `err`.
bool read_int(const json::Value& v, const std::string& path, long long lo, long long hi, int& out, std::string& err) {
    if (v.type != json::Value::Type::Number || !v.integral) {
        err = "'" + path + "' must be an integer in [" + std::to_string(lo) + ", " + std::to_string(hi) + "], got " +
              (v.type == json::Value::Type::Number ? "a non-integer number" : std::string("a ") + v.type_name());
        return false;
    }
    if (!v.fits_int64 || v.integer < lo || v.integer > hi) {
        err = "'" + path + "' must be an integer in [" + std::to_string(lo) + ", " + std::to_string(hi) + "]";
        return false;
    }
    out = static_cast<int>(v.integer);
    return true;
}

bool require_object(const json::Value& v, const std::string& path, std::string& err) {
    if (v.type == json::Value::Type::Object) return true;
    err = "'" + path + "' must be an object, got a " + v.type_name();
    return false;
}

// Applies a set_personality document to `p`. Returns false (with `err`) on the first violation.
bool apply_personality(const json::Value& doc, Personality& p, std::string& err) {
    if (doc.type != json::Value::Type::Object) {
        err = std::string("expected a JSON object, got a ") + doc.type_name();
        return false;
    }
    for (const json::Member& m : doc.object) {
        const json::Value& v = m.value;
        if (m.key == "name") {
            if (v.type != json::Value::Type::String) {
                err = std::string("'name' must be a string, got a ") + v.type_name();
                return false;
            }
            const bool printable = std::all_of(v.string.begin(), v.string.end(), [](char c) {
                return static_cast<unsigned char>(c) > 0x20 && static_cast<unsigned char>(c) < 0x7F;
            });
            if (v.string.empty() || v.string.size() > 64 || !printable) {
                err = "'name' must be 1-64 printable ASCII characters without spaces";
                return false;
            }
            p.name = v.string;
        } else if (m.key == "weights") {
            if (!require_object(v, "weights", err)) return false;
            for (const json::Member& w : v.object) {
                const auto it = std::find(TERM_NAMES.begin(), TERM_NAMES.end(), w.key);
                if (it == TERM_NAMES.end()) {
                    err = "unknown key 'weights." + w.key + "'";
                    return false;
                }
                const auto term = static_cast<std::size_t>(it - TERM_NAMES.begin());
                if (!read_int(w.value, "weights." + w.key, 0, 400, p.weights[term], err)) return false;
            }
        } else if (m.key == "ks_own") {
            if (!read_int(v, "ks_own", 0, 400, p.caution, err)) return false;
        } else if (m.key == "ks_enemy") {
            if (!read_int(v, "ks_enemy", 0, 400, p.aggression, err)) return false;
        } else if (m.key == "contempt") {
            if (!read_int(v, "contempt", -500, 500, p.contempt, err)) return false;
        } else if (m.key == "bot") {
            if (!require_object(v, "bot", err)) return false;
            for (const json::Member& b : v.object) {
                if (b.key == "enabled") {
                    if (b.value.type != json::Value::Type::Bool) {
                        err = std::string("'bot.enabled' must be a boolean, got a ") + b.value.type_name();
                        return false;
                    }
                    p.bot_mode = b.value.boolean;
                } else if (b.key == "target_elo") {
                    if (!read_int(b.value, "bot.target_elo", 400, 3200, p.target_elo, err)) return false;
                } else if (b.key == "temperature") {
                    if (!read_int(b.value, "bot.temperature", 0, 1000, p.base_temperature, err)) return false;
                } else if (b.key == "multipv") {
                    if (!read_int(b.value, "bot.multipv", 1, 32, p.bot_multipv, err)) return false;
                } else if (b.key == "seed") {
                    int seed = 0;
                    if (!read_int(b.value, "bot.seed", 0, 2147483647, seed, err)) return false;
                    p.seed = static_cast<unsigned>(seed);
                } else {
                    err = "unknown key 'bot." + b.key + "'";
                    return false;
                }
            }
        } else {
            err = "unknown key '" + m.key + "'";
            return false;
        }
    }
    return true;
}

}  // namespace

void UciEngine::cmd_set_personality(const std::string& line) {
    // set_personality json <compact-json>: the JSON is the raw remainder of the line.
    static constexpr const char* usage = "usage: set_personality json <json-object>";
    const auto skip_ws = [&](std::size_t i) {
        while (i < line.size() && std::isspace(static_cast<unsigned char>(line[i]))) ++i;
        return i;
    };
    const auto token_end = [&](std::size_t i) {
        while (i < line.size() && !std::isspace(static_cast<unsigned char>(line[i]))) ++i;
        return i;
    };
    std::size_t pos = token_end(skip_ws(0));  // past "set_personality"
    const std::size_t kw_begin = skip_ws(pos);
    const std::size_t kw_end = token_end(kw_begin);
    if (lower(line.substr(kw_begin, kw_end - kw_begin)) != "json") {
        emit_error("set_personality", usage);
        return;
    }
    pos = skip_ws(kw_end);
    std::string_view payload(line);
    payload.remove_prefix(pos);

    json::ParseError perr;
    const std::optional<json::Value> doc = json::parse(payload, perr);
    if (!doc) {
        emit_error("set_personality", perr.describe());
        return;
    }
    Personality next = personality_;
    std::string err;
    if (!apply_personality(*doc, next, err)) {
        emit_error("set_personality", err);
        return;
    }
    const bool reseed_needed = next.seed != personality_.seed;
    personality_ = std::move(next);
    searcher_.set_personality(personality_);  // hot-swap: the TT is cleared before the next search
    if (reseed_needed) reseed();
    emit("personality " + personality_json());
}

void UciEngine::cmd_eval_json(const std::vector<std::string>& t) {
    // eval_json            -> objective (neutral personality) breakdown
    // eval_json weighted   -> current personality, engine colour = side to move
    const std::string keyword = lower(t[0]) == "trace" ? "trace" : "eval_json";
    bool weighted = false;
    for (std::size_t i = 1; i < t.size(); ++i) {
        if (lower(t[i]) == "weighted") {
            weighted = true;
        } else {
            emit_error(keyword, "unknown argument '" + t[i] + "' (usage: eval_json [weighted])");
            return;
        }
    }
    EvalTrace tr;
    if (weighted)
        (void)searcher_.evaluator().evaluate(board_, personality_, board_.sideToMove(), &tr);
    else
        tr = searcher_.evaluator().trace(board_);
    emit(keyword + " " + tr.to_json(board_.getFen()));
}

void UciEngine::cmd_see(const std::vector<std::string>& t) {
    if (t.size() != 2) {
        emit_error("see", "usage: see <uci-move>");
        return;
    }
    Move m = Move::NO_MOVE;
    try {
        m = parse_uci_move(board_, t[1]);
    } catch (...) {
        m = Move::NO_MOVE;
    }
    Movelist legal;
    movegen::legalmoves(legal, board_);
    if (m == Move::NO_MOVE || std::find(legal.begin(), legal.end(), m) == legal.end()) {
        emit_error("see", "illegal move: " + t[1]);
        return;
    }
    emit("see {\"move\":" + json_string(t[1]) + ",\"value\":" + std::to_string(Searcher::see(board_, m)) + "}");
}

namespace {

std::string eval_params_json(const EvalParams& p) {
    std::string s = "eval_params {\"groups\":[";
    for (std::size_t g = 0; g < PARAM_GROUPS.size(); ++g) {
        if (g > 0) s += ',';
        s += "{\"name\":" + json_string(std::string(PARAM_GROUPS[g].name)) +
             ",\"offset\":" + std::to_string(PARAM_GROUPS[g].offset) +
             ",\"size\":" + std::to_string(PARAM_GROUPS[g].size) + "}";
    }
    std::string mg, eg;
    for (std::size_t i = 0; i < p.v.size(); ++i) {
        if (i > 0) {
            mg += ',';
            eg += ',';
        }
        mg += std::to_string(p.v[i].mg);
        eg += std::to_string(p.v[i].eg);
    }
    return s + "],\"mg\":[" + mg + "],\"eg\":[" + eg + "]}";
}

}  // namespace

void UciEngine::cmd_eval_params(const std::vector<std::string>& t) {
    // eval_params | eval_params set <index> <mg> <eg> | eval_params reset (ARCHITECTURE.md §10.2)
    static constexpr const char* usage = "usage: eval_params [set <index> <mg> <eg> | reset]";
    if (t.size() == 1) {
        emit(eval_params_json(searcher_.evaluator().params()));
        return;
    }
    const std::string sub = lower(t[1]);
    EvalParams next = searcher_.evaluator().params();
    if (sub == "reset" && t.size() == 2) {
        next = Evaluator::default_params();
    } else if (sub == "set" && t.size() == 5) {
        long long index = 0, mg = 0, eg = 0;
        if (!parse_int(t[2], index) || !parse_int(t[3], mg) || !parse_int(t[4], eg)) {
            emit_error("eval_params", usage);
            return;
        }
        if (index < 0 || index >= P_COUNT) {
            emit_error("eval_params", "index out of range 0.." + std::to_string(P_COUNT - 1) + ": " + t[2]);
            return;
        }
        if (mg < -PARAM_LIMIT || mg > PARAM_LIMIT || eg < -PARAM_LIMIT || eg > PARAM_LIMIT) {
            emit_error("eval_params", "values must be within +-" + std::to_string(PARAM_LIMIT));
            return;
        }
        next.v[static_cast<std::size_t>(index)] = {static_cast<int>(mg), static_cast<int>(eg)};
    } else {
        emit_error("eval_params", usage);
        return;
    }
    searcher_.set_eval_params(next);  // no cached score of the old parameters may survive
    emit(eval_params_json(searcher_.evaluator().params()));
}

void UciEngine::cmd_eval_coeffs() {
    EvalCoeffs co;
    const int total = searcher_.evaluator().coefficients(board_, co);
    std::string s = "eval_coeffs {\"phase\":" + std::to_string(Evaluator::phase(board_)) +
                    ",\"total\":" + std::to_string(total) + ",\"fixed\":{\"mg\":" + std::to_string(co.fixed.mg) +
                    ",\"eg\":" + std::to_string(co.fixed.eg) + "},\"coeffs\":[";
    bool first = true;
    for (std::size_t i = 0; i < co.count.size(); ++i) {
        if (co.count[i] == 0) continue;
        if (!first) s += ',';
        first = false;
        s += "[" + std::to_string(i) + "," + std::to_string(co.count[i]) + "]";
    }
    emit(s + "]}");
}

void UciEngine::cmd_bench(const std::vector<std::string>& t) {
    // bench [depth N]: fixed positions, neutral personality, fresh hash per position.
    int depth = BENCH_DEFAULT_DEPTH;
    for (std::size_t i = 1; i < t.size(); i += 2) {
        if (lower(t[i]) != "depth") {
            emit_error("bench", "unknown parameter '" + t[i] + "' (usage: bench [depth 1..20])");
            return;
        }
        long long v = 0;
        if (i + 1 >= t.size() || !parse_int(t[i + 1], v) || v < 1 || v > BENCH_MAX_DEPTH) {
            emit_error("bench", "usage: bench [depth 1..20]");
            return;
        }
        depth = static_cast<int>(v);
    }
    static const std::array<const char*, 8> positions = {
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
        "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
        "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1",
        "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8",
        "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
        "r1bq1rk1/pppn1ppp/4p3/3pP3/1b1P4/2NB1N2/PPP2PPP/R1BQK2R w KQ - 0 8",
        "8/5pk1/6p1/8/3R4/6P1/5PK1/3r4 w - - 0 1",
    };
    launch([this, depth]() {
        const Personality saved = searcher_.personality();
        searcher_.set_personality(Personality{});
        // The signature must not depend on the user's Hash setting: bench always uses the default size.
        if (hash_mb_ != DEFAULT_HASH_MB) searcher_.set_hash(DEFAULT_HASH_MB);
        // The signature never depends on SearchFeatures: every technique is on during bench.
        const SearchFeatures saved_features = searcher_.features();
        searcher_.set_features(SearchFeatures{});
        SearchLimits lim;
        lim.depth = depth;
        std::uint64_t total = 0;
        std::string per;
        const auto start = std::chrono::steady_clock::now();
        for (const char* fen : positions) {
            if (stop_requested_.load()) break;
            searcher_.clear();
            const SearchResult r = searcher_.search(Board(fen), lim);
            total += r.nodes;
            if (!per.empty()) per += ',';
            per += std::to_string(r.nodes);
        }
        const auto ms =
            std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - start).count();
        if (hash_mb_ != DEFAULT_HASH_MB) searcher_.set_hash(hash_mb_);
        searcher_.clear();
        searcher_.set_personality(saved);
        searcher_.set_features(saved_features);
        // A stopped search returns early: its node counts are not the signature, so never report them as one.
        if (stop_requested_.load()) {
            emit_error("bench", "interrupted by stop/quit before completion; no signature reported");
            return;
        }
        emit("bench {\"depth\":" + std::to_string(depth) + ",\"positions\":" + std::to_string(positions.size()) +
             ",\"nodes\":" + std::to_string(total) + ",\"time_ms\":" + std::to_string(ms) +
             ",\"nps\":" + std::to_string(total * 1000 / static_cast<std::uint64_t>(std::max<long long>(1, ms))) +
             ",\"per_position\":[" + per + "]}");
    });
}

void UciEngine::cmd_perft(const std::vector<std::string>& t, bool divide) {
    long long depth = 0;
    if (t.size() < 2 || !parse_int(t[1], depth) || depth < 0 || depth > 12) {
        emit_error(divide ? "divide" : "perft", "usage: perft <depth 0..12>");
        return;
    }
    const auto start = std::chrono::steady_clock::now();
    Board b = board_;
    std::uint64_t total = 0;
    std::string moves_json;
    if (divide && depth >= 1) {
        Movelist moves;
        movegen::legalmoves(moves, b);
        for (const Move& m : moves) {
            b.makeMove(m);
            const std::uint64_t n = perft(b, static_cast<int>(depth) - 1);
            b.unmakeMove(m);
            total += n;
            if (!moves_json.empty()) moves_json += ',';
            moves_json += json_string(move_str(m)) + ":" + std::to_string(n);
        }
    } else {
        total = perft(b, static_cast<int>(depth));
    }
    const auto ms =
        std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - start).count();
    std::string s = std::string(divide ? "divide" : "perft") + " {\"depth\":" + std::to_string(depth) +
                    ",\"nodes\":" + std::to_string(total) + ",\"time_ms\":" + std::to_string(ms) +
                    ",\"nps\":" + std::to_string(total * 1000 / static_cast<std::uint64_t>(std::max<long long>(1, ms)));
    if (divide) s += ",\"moves\":{" + moves_json + "}";
    s += '}';
    emit(s);
}

}  // namespace regence
