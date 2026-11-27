#include "uci_parse.hpp"

#include <algorithm>
#include <cctype>
#include <cstdint>
#include <iterator>
#include <sstream>
#include <utility>

namespace regence {

using namespace chess;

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

Move parse_uci_move(const Board& board, const std::string& text) {
    const auto file = [](char c) { return c >= 'a' && c <= 'h'; };
    const auto rank = [](char c) { return c >= '1' && c <= '8'; };
    const bool shape = (text.size() == 4 || text.size() == 5) && file(text[0]) && rank(text[1]) && file(text[2]) &&
                       rank(text[3]) &&
                       (text.size() == 4 || std::string_view("qrbn").find(text[4]) != std::string_view::npos);
    if (!shape) return Move::NO_MOVE;
    return uci::uciToMove(board, text);
}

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

std::string san_key(std::string_view san) {
    std::string s(san);
    if (s.size() >= 4 && s.compare(s.size() - 4, 4, "e.p.") == 0) s.resize(s.size() - 4);
    while (!s.empty() && std::string_view("+#!?").find(s.back()) != std::string_view::npos) s.pop_back();
    if (s == "0-0") s = "O-O";
    if (s == "0-0-0") s = "O-O-O";
    std::erase(s, '=');
    return s;
}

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

// True when the castling field uses only the letters of standard FEN, X-FEN and Shredder-FEN.
bool castling_field_charset(const std::string& fen) {
    const auto fields = split(fen);
    if (fields.size() < 3) return true;
    return fields[2].find_first_not_of("KQkqABCDEFGHabcdefgh-") == std::string::npos;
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

// Every castling right needs its king on the back rank and an own rook on the right's file (chess-library
// derives the side from where that rook stands); in standard chess the king must be on the e-file and
// the rook on the a- or h-file. chess-library accepts rights without them: move generation then indexes its tables
// with an invalid file (an out-of-bounds read found by fuzzing a Chess960 FEN), or, with the king on f1 in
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

namespace {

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

}  // namespace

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

bool is_numeric_go_key(const std::string& k) {
    static const char* const keys[] = {"depth", "movetime", "nodes",     "wtime",   "btime",
                                       "winc",  "binc",     "movestogo", "multipv", "mate"};
    return std::find(std::begin(keys), std::end(keys), k) != std::end(keys);
}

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

}  // namespace regence
