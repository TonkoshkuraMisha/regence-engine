#include "tablebase.hpp"

#include <memory>

#include <tbprobe.h>

namespace regence::tb {

using namespace chess;

namespace {

struct Sets {
    std::uint64_t white, black, kings, queens, rooks, bishops, knights, pawns;
    unsigned ep;
    bool white_to_move;
};

Sets sets_of(const Board& b) {
    const Square ep = b.enpassantSq();
    return {b.us(Color::WHITE).getBits(),
            b.us(Color::BLACK).getBits(),
            b.pieces(PieceType::KING).getBits(),
            b.pieces(PieceType::QUEEN).getBits(),
            b.pieces(PieceType::ROOK).getBits(),
            b.pieces(PieceType::BISHOP).getBits(),
            b.pieces(PieceType::KNIGHT).getBits(),
            b.pieces(PieceType::PAWN).getBits(),
            ep == Square::NO_SQ ? 0U : static_cast<unsigned>(ep.index()),
            b.sideToMove() == Color::WHITE};
}

Wdl wdl_of(unsigned fathom_wdl) {
    switch (fathom_wdl) {
        case TB_WIN:
            return Wdl::Win;
        case TB_CURSED_WIN:
            return Wdl::CursedWin;
        case TB_DRAW:
            return Wdl::Draw;
        case TB_BLESSED_LOSS:
            return Wdl::BlessedLoss;
        default:
            return Wdl::Loss;
    }
}

// Fathom's root ranks: >= 900 a win under the 50-move rule, > 0 a cursed win, 0 a draw, > -900 a blessed loss.
Wdl wdl_of_rank(int rank) {
    if (rank >= 900) return Wdl::Win;
    if (rank > 0) return Wdl::CursedWin;
    if (rank == 0) return Wdl::Draw;
    if (rank > -900) return Wdl::BlessedLoss;
    return Wdl::Loss;
}

PieceType promotion_of(unsigned promotes) {
    switch (promotes) {
        case TB_PROMOTES_QUEEN:
            return PieceType::QUEEN;
        case TB_PROMOTES_ROOK:
            return PieceType::ROOK;
        case TB_PROMOTES_BISHOP:
            return PieceType::BISHOP;
        case TB_PROMOTES_KNIGHT:
            return PieceType::KNIGHT;
        default:
            return PieceType::NONE;
    }
}

}  // namespace

int init(const std::string& path) {
    const std::string p = path == "<empty>" ? std::string() : path;
    if (!tb_init(p.c_str())) return 0;
    return static_cast<int>(TB_LARGEST);
}

int largest() { return static_cast<int>(TB_LARGEST); }

bool probe_wdl(const Board& board, Wdl& out) {
    if (!board.castlingRights().isEmpty() || board.halfMoveClock() != 0) return false;
    if (board.occ().count() > static_cast<int>(TB_LARGEST)) return false;
    const Sets s = sets_of(board);
    const unsigned r = tb_probe_wdl(s.white, s.black, s.kings, s.queens, s.rooks, s.bishops, s.knights, s.pawns, 0, 0,
                                    s.ep, s.white_to_move);
    if (r == TB_RESULT_FAILED) return false;
    out = wdl_of(r);
    return true;
}

bool rank_root(const Board& board, bool has_repeated, std::vector<RootMove>& out, bool& used_dtz) {
    out.clear();
    if (!board.castlingRights().isEmpty() || board.occ().count() > static_cast<int>(TB_LARGEST)) return false;
    const Sets s = sets_of(board);
    // TbRootMoves holds a PV per move (about 100 KB): on the heap, once per search.
    auto moves = std::make_unique<TbRootMoves>();
    used_dtz = tb_probe_root_dtz(s.white, s.black, s.kings, s.queens, s.rooks, s.bishops, s.knights, s.pawns,
                                 board.halfMoveClock(), 0, s.ep, s.white_to_move, has_repeated, true, moves.get()) != 0;
    if (!used_dtz && tb_probe_root_wdl(s.white, s.black, s.kings, s.queens, s.rooks, s.bishops, s.knights, s.pawns,
                                       board.halfMoveClock(), 0, s.ep, s.white_to_move, true, moves.get()) == 0)
        return false;

    Movelist legal;
    movegen::legalmoves(legal, board);
    for (unsigned i = 0; i < moves->size; ++i) {
        const TbRootMove& rm = moves->moves[i];
        const int from = static_cast<int>(TB_MOVE_FROM(rm.move));
        const int to = static_cast<int>(TB_MOVE_TO(rm.move));
        const PieceType promo = promotion_of(TB_MOVE_PROMOTES(rm.move));
        for (const Move& m : legal) {
            if (m.from().index() != from || m.to().index() != to) continue;
            if ((m.typeOf() == Move::PROMOTION ? m.promotionType() : PieceType(PieceType::NONE)) != promo) continue;
            out.push_back({m, rm.tbRank, wdl_of_rank(rm.tbRank)});
            break;
        }
    }
    if (out.size() != static_cast<std::size_t>(legal.size())) {
        out.clear();
        return false;
    }
    return true;
}

const char* wdl_name(Wdl w) {
    switch (w) {
        case Wdl::Win:
            return "win";
        case Wdl::CursedWin:
            return "cursed_win";
        case Wdl::Draw:
            return "draw";
        case Wdl::BlessedLoss:
            return "blessed_loss";
        default:
            return "loss";
    }
}

}  // namespace regence::tb
