#include "uci_ext.hpp"

// Start positions: `position` and `replay` (ARCHITECTURE.md §6.1, §6.2).

#include <utility>

#include "json_writer.hpp"
#include "uci_parse.hpp"

namespace regence {

using namespace chess;

namespace {

// `outcome` of `replay` (§6.2) for the final position.
void write_outcome(JsonWriter& w, const Board& b) {
    switch (b.isGameOver().first) {
        case GameResultReason::CHECKMATE:
            w.value("checkmate");
            break;
        case GameResultReason::STALEMATE:
            w.value("stalemate");
            break;
        case GameResultReason::INSUFFICIENT_MATERIAL:
            w.value("insufficient_material");
            break;
        case GameResultReason::FIFTY_MOVE_RULE:
            w.value("fifty_moves");
            break;
        case GameResultReason::THREEFOLD_REPETITION:
            w.value("threefold_repetition");
            break;
        default:
            w.null();
    }
}

}  // namespace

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
    JsonWriter w;
    w.begin_object().field("fen", b.getFen()).key("plies").begin_array();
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
            w.begin_object().field("uci", move_str(m)).field("san", san).field("fen", b.getFen()).field("check", check);
            if (with_quiet) w.field("quiet", !check && searcher_.quiescence_line(b).empty());
            w.end_object();
        }
    }
    if (with_quiet) searcher_.set_personality(saved);
    w.end_array().key("outcome");
    write_outcome(w, b);
    w.end_object();
    emit("replay " + w.str());
}

}  // namespace regence
