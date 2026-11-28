#include "motifs.hpp"

// The detection rules of ARCHITECTURE.md §6.7, one member function per row of its table. Squares are plain
// indices (a1 = 0 … h8 = 63) inside this unit and chess::Square in the result.

#include <algorithm>
#include <array>
#include <cstdlib>
#include <string>
#include <utility>

namespace regence {

using namespace chess;

namespace {

int value_of(PieceType pt) {
    if (pt == PieceType::PAWN) return 1;
    if (pt == PieceType::KNIGHT || pt == PieceType::BISHOP) return 3;
    if (pt == PieceType::ROOK) return 5;
    if (pt == PieceType::QUEEN) return 9;
    if (pt == PieceType::KING) return 100;
    return 0;
}

// S's material minus E's in centipawns (pawn 100, minor 300, rook 500, queen 900).
int balance(const Board& b, Color s) {
    const auto material = [&b](Color c) {
        return 100 * b.pieces(PieceType::PAWN, c).count() +
               300 * (b.pieces(PieceType::KNIGHT, c).count() + b.pieces(PieceType::BISHOP, c).count()) +
               500 * b.pieces(PieceType::ROOK, c).count() + 900 * b.pieces(PieceType::QUEEN, c).count();
    };
    return material(s) - material(~s);
}

bool checkmated(const Board& b) {
    if (!b.inCheck()) return false;
    Movelist moves;
    movegen::legalmoves(moves, b);
    return moves.empty();
}

Bitboard attackers_of(const Board& b, Color c, int sq) { return attacks::attackers(b, c, Square(sq)); }
bool defended(const Board& b, Color c, int sq) { return !attackers_of(b, c, sq).empty(); }

// The squares attacked by the piece on `sq` in the occupancy of `b`.
Bitboard piece_attacks(const Board& b, int sq) {
    const Piece p = b.at(Square(sq));
    const Square s(sq);
    const PieceType pt = p.type();
    if (pt == PieceType::PAWN) return attacks::pawn(p.color(), s);
    if (pt == PieceType::KNIGHT) return attacks::knight(s);
    if (pt == PieceType::BISHOP) return attacks::bishop(s, b.occ());
    if (pt == PieceType::ROOK) return attacks::rook(s, b.occ());
    if (pt == PieceType::QUEEN) return attacks::queen(s, b.occ());
    if (pt == PieceType::KING) return attacks::king(s);
    return Bitboard(0);
}

int min_attacker_value(const Board& b, Color c, int sq) {
    Bitboard a = attackers_of(b, c, sq);
    int least = 1000;
    while (!a.empty()) least = std::min(least, value_of(b.at(Square(a.pop())).type()));
    return least;
}

std::vector<int> squares_of(Bitboard bb) {
    std::vector<int> out;
    while (!bb.empty()) out.push_back(bb.pop());
    return out;
}

// The square index as seen from `side` (a1 = that side's own left corner), the order of listed squares.
int relative(int sq, Color side) { return side == Color::WHITE ? sq : sq ^ 56; }

void sort_relative(std::vector<int>& squares, Color side) {
    std::sort(squares.begin(), squares.end(), [side](int a, int b) { return relative(a, side) < relative(b, side); });
}

struct Direction {
    int df;
    int dr;
};
constexpr std::array<Direction, 4> DIAGONALS = {{{1, 1}, {1, -1}, {-1, 1}, {-1, -1}}};
constexpr std::array<Direction, 4> LINES = {{{1, 0}, {-1, 0}, {0, 1}, {0, -1}}};

bool is_slider(PieceType pt) { return pt == PieceType::BISHOP || pt == PieceType::ROOK || pt == PieceType::QUEEN; }

// The directions a slider of type `pt` moves in.
std::vector<Direction> rays_of(PieceType pt) {
    std::vector<Direction> out;
    if (pt == PieceType::BISHOP || pt == PieceType::QUEEN) out.insert(out.end(), DIAGONALS.begin(), DIAGONALS.end());
    if (pt == PieceType::ROOK || pt == PieceType::QUEEN) out.insert(out.end(), LINES.begin(), LINES.end());
    return out;
}

// The first two occupied squares from `from` (exclusive) in direction `d` (-1 where none), and whether the ray
// crossed the empty square `via` before reaching the first one.
struct RayHits {
    int first = -1;
    int second = -1;
    bool via_crossed = false;
};

RayHits walk(const Board& b, int from, Direction d, int via = -1) {
    RayHits h;
    int f = (from & 7) + d.df;
    int r = (from >> 3) + d.dr;
    while (f >= 0 && f < 8 && r >= 0 && r < 8) {
        const int sq = r * 8 + f;
        if (b.at(Square(sq)) != Piece::NONE) {
            if (h.first >= 0) {
                h.second = sq;
                break;
            }
            h.first = sq;
        } else if (sq == via && h.first < 0) {
            h.via_crossed = true;
        }
        f += d.df;
        r += d.dr;
    }
    return h;
}

// Whether `sq` lies strictly between `a` and `b` on one rank, file or diagonal.
bool between(int a, int b, int sq) {
    const int df = (b & 7) - (a & 7);
    const int dr = (b >> 3) - (a >> 3);
    if (df != 0 && dr != 0 && std::abs(df) != std::abs(dr)) return false;
    const int sf = (df > 0) - (df < 0);
    const int sr = (dr > 0) - (dr < 0);
    for (int f = (a & 7) + sf, r = (a >> 3) + sr; f != (b & 7) || r != (b >> 3); f += sf, r += sr)
        if (r * 8 + f == sq) return true;
    return false;
}

struct Pin {
    int pinner;
    int pinned;
    int behind;
    bool operator==(const Pin&) const = default;
};

// Every pin by a slider of `s`: an enemy non-king piece first on the ray and, right behind it, the enemy king or a
// more valuable enemy piece. Ordered by the pinner's and the pinned piece's relative square.
std::vector<Pin> pins_of(const Board& b, Color s) {
    std::vector<Pin> out;
    const Bitboard sliders =
        b.pieces(PieceType::BISHOP, s) | b.pieces(PieceType::ROOK, s) | b.pieces(PieceType::QUEEN, s);
    for (const int from : squares_of(sliders)) {
        for (const Direction d : rays_of(b.at(Square(from)).type())) {
            const RayHits h = walk(b, from, d);
            if (h.first < 0 || h.second < 0) continue;
            const Piece x = b.at(Square(h.first));
            const Piece y = b.at(Square(h.second));
            if (x.color() != ~s || y.color() != ~s || x.type() == PieceType::KING) continue;
            if (y.type() == PieceType::KING || value_of(y.type()) > value_of(x.type()))
                out.push_back({from, h.first, h.second});
        }
    }
    std::sort(out.begin(), out.end(), [s](const Pin& a, const Pin& b) {
        return std::pair(relative(a.pinner, s), relative(a.pinned, s)) <
               std::pair(relative(b.pinner, s), relative(b.pinned, s));
    });
    return out;
}

// One move of the line with the positions around it.
struct Step {
    Board before;
    Board after;
    Move move{};
    Color side = Color::WHITE;  // S of this ply
    int from = 0;
    int dest = 0;                       // where the moved piece stands afterwards (the king's square for castling)
    PieceType moved = PieceType::NONE;  // its type before the move
    bool capture = false;
    int captured_sq = -1;
    PieceType captured = PieceType::NONE;
};

class Detector {
public:
    Detector(const Board& start, const std::vector<Move>& line) : final_(start) {
        const std::size_t examined = std::min<std::size_t>(line.size(), MOTIF_MAX_PLIES);
        examined_ = static_cast<int>(examined);
        last_ = static_cast<int>(line.size()) - 1;
        for (std::size_t k = 0; k < line.size(); ++k) {
            const Move m = line[k];
            if (k < examined + 2) steps_.push_back(make_step(final_, m));
            final_.makeMove(m);
        }
        final_mate_ = checkmated(final_);
    }

    std::vector<Motif> run() {
        for (int k = 0; k < examined_; ++k) {
            hanging_piece(k);
            fork(k);
            pin(k);
            skewer(k);
            discovered(k);
            double_check(k);
            removal_of_defender(k);
            deflection(k);
            attraction(k);
            trapped_piece(k);
            mates(k);
            intermezzo(k);
            x_ray(k);
            overloaded_defender(k);
        }
        std::stable_sort(found_.begin(), found_.end(), [](const Motif& a, const Motif& b) {
            return std::pair(a.ply, static_cast<int>(a.kind)) < std::pair(b.ply, static_cast<int>(b.kind));
        });
        return found_;
    }

private:
    static Step make_step(const Board& b, Move m) {
        Step s;
        s.before = b;
        s.move = m;
        s.side = b.sideToMove();
        s.from = m.from().index();
        s.moved = b.at(m.from()).type();
        if (m.typeOf() == Move::CASTLING)
            s.dest = Square::castling_king_square(m.to().index() > m.from().index(), s.side).index();
        else
            s.dest = m.to().index();
        s.capture = b.isCapture(m);
        if (s.capture) {
            s.captured_sq = m.typeOf() == Move::ENPASSANT ? (s.side == Color::WHITE ? s.dest - 8 : s.dest + 8) : s.dest;
            s.captured = b.at(Square(s.captured_sq)).type();
        }
        s.after = b;
        s.after.makeMove(m);
        return s;
    }

    [[nodiscard]] bool has_step(int k) const { return k >= 0 && k < static_cast<int>(steps_.size()); }

    // The line confirms a motif of ply k with threshold t: it ends in mate of E, or S gained at least t.
    [[nodiscard]] bool confirms(int k, int t) const {
        const Color s = steps_[k].side;
        if (final_mate_ && final_.sideToMove() == ~s) return true;
        return balance(final_, s) - balance(steps_[k].before, s) >= t;
    }

    void add(MotifKind kind, int k, const std::vector<int>& squares) {
        Motif m;
        m.kind = kind;
        m.ply = k;
        m.side = steps_[k].side;
        m.move = steps_[k].move;
        const Step& st = steps_[k];
        for (const int sq : squares) {
            m.squares.emplace_back(sq);
            const bool taken = (kind == MotifKind::HANGING_PIECE || kind == MotifKind::REMOVAL_OF_DEFENDER) &&
                               st.capture && sq == st.captured_sq;
            m.pieces.push_back(taken ? st.before.at(Square(sq)) : st.after.at(Square(sq)));
        }
        found_.push_back(std::move(m));
    }

    void hanging_piece(int k) {
        // Only S's first move of the line: later captures of undefended pieces collect what a tactic won.
        if (k > 1) return;
        const Step& st = steps_[k];
        if (!st.capture) return;
        const PieceType ct = st.captured;
        if (ct == PieceType::PAWN || ct == PieceType::KING || ct == PieceType::NONE) return;
        if (defended(st.before, ~st.side, st.captured_sq)) return;
        if (k == 1 && steps_[0].capture && steps_[0].dest == st.captured_sq) return;  // a recapture
        if (confirms(k, 200)) add(MotifKind::HANGING_PIECE, k, {st.captured_sq});
    }

    // Enemy pieces attacked by the piece that moved at ply k that are targets (§6.7), relative order.
    [[nodiscard]] std::vector<int> targets(const Step& st) const {
        const Color e = ~st.side;
        const PieceType mover = st.after.at(Square(st.dest)).type();
        std::vector<int> out;
        for (const int sq : squares_of(piece_attacks(st.after, st.dest) & st.after.us(e))) {
            const PieceType x = st.after.at(Square(sq)).type();
            if (x == PieceType::KING || value_of(x) > value_of(mover) ||
                (x != PieceType::PAWN && !defended(st.after, e, sq)))
                out.push_back(sq);
        }
        sort_relative(out, st.side);
        return out;
    }

    void fork(int k) {
        const Step& st = steps_[k];
        const std::vector<int> t = targets(st);
        if (t.size() < 2 || !confirms(k, 200)) return;
        // E takes the forking piece with a more valuable one and S takes back (a losing capture forced by the
        // fork); otherwise one of the forked pieces (not the king) is taken by S at its next or second next move.
        // When the forking piece is taken otherwise, the gain came from elsewhere (a discovered attack, a removed
        // defender, a sacrifice for mate).
        const bool taken = has_step(k + 1) && steps_[k + 1].capture && steps_[k + 1].captured_sq == st.dest;
        const bool forced = taken && value_of(steps_[k + 1].moved) > value_of(st.after.at(Square(st.dest)).type());
        const bool wins =
            taken ? forced && has_step(k + 2) && steps_[k + 2].capture && steps_[k + 2].captured_sq == st.dest
                  : std::any_of(t.begin(), t.end(), [&](int sq) {
                        return st.after.at(Square(sq)).type() != PieceType::KING && captured_soon(k, sq);
                    });
        if (!wins) return;
        std::vector<int> squares{st.dest};
        squares.insert(squares.end(), t.begin(), t.end());
        add(MotifKind::FORK, k, squares);
    }

    // S captures on `sq` at ply k+2 or k+4.
    [[nodiscard]] bool captured_soon(int k, int sq) const {
        for (const int j : {k + 2, k + 4})
            if (has_step(j) && steps_[j].capture && steps_[j].captured_sq == sq) return true;
        return false;
    }

    void pin(int k) {
        const Step& st = steps_[k];
        const std::vector<Pin> all = pins_of(st.after, st.side);
        std::vector<Pin> now = all;
        // A newly pinned pawn is rarely the point; a pinned pawn that cannot take is (variant c).
        now.erase(std::remove_if(now.begin(), now.end(),
                                 [&](const Pin& p) { return st.after.at(Square(p.pinned)).type() == PieceType::PAWN; }),
                  now.end());
        if (all.empty() || !confirms(k, 100)) return;
        const std::vector<Pin> before = pins_of(st.before, st.side);
        // (a) A new pin whose piece is won soon after (a pin that merely stands is often beside the point, e.g. on
        // the way to a mate).
        for (const Pin& p : now) {
            if (std::find(before.begin(), before.end(), p) == before.end() && captured_soon(k, p.pinned)) {
                add(MotifKind::PIN, k, {p.pinner, p.pinned, p.behind});
                return;
            }
        }
        // (b) The moved piece attacks a pinned piece that is worth more or not defended.
        const Color e = ~st.side;
        const int mover = value_of(st.after.at(Square(st.dest)).type());
        const Bitboard attacked = piece_attacks(st.after, st.dest);
        for (const Pin& p : now) {
            if (p.pinner == st.dest || !attacked.check(p.pinned)) continue;
            if (value_of(st.after.at(Square(p.pinned)).type()) > mover || !defended(st.after, e, p.pinned)) {
                add(MotifKind::PIN, k, {p.pinner, p.pinned, p.behind});
                return;
            }
        }
        // (c) The moved piece stands where only a piece pinned to the king could take it.
        if (!attackers_of(st.after, e, st.dest).empty()) {
            Movelist replies;
            movegen::legalmoves(replies, st.after);
            const bool takes =
                std::any_of(replies.begin(), replies.end(), [&](const Move& m) { return m.to().index() == st.dest; });
            if (takes) return;
            for (const Pin& p : all) {
                const bool royal = st.after.at(Square(p.behind)).type() == PieceType::KING;
                if (royal && attackers_of(st.after, e, st.dest).check(p.pinned)) {
                    add(MotifKind::PIN, k, {p.pinner, p.pinned, p.behind});
                    return;
                }
            }
        }
    }

    void skewer(int k) {
        const Step& st = steps_[k];
        const PieceType pt = st.after.at(Square(st.dest)).type();
        if (!is_slider(pt) || !has_step(k + 2)) return;
        const Step& next = steps_[k + 2];
        if (!next.capture || next.from != st.dest) return;
        const Color e = ~st.side;
        for (const Direction d : rays_of(pt)) {
            const RayHits h = walk(st.after, st.dest, d);
            if (h.first < 0 || h.second < 0 || h.second != next.captured_sq) continue;
            const Piece x = st.after.at(Square(h.first));
            const Piece y = st.after.at(Square(h.second));
            if (x.color() != e || y.color() != e || y.type() == PieceType::PAWN) continue;
            if (x.type() == PieceType::KING || value_of(x.type()) > value_of(y.type())) {
                add(MotifKind::SKEWER, k, {st.dest, h.first, h.second});
                return;
            }
        }
    }

    void discovered(int k) {
        const Step& st = steps_[k];
        const Color s = st.side;
        const Color e = ~s;
        const Bitboard sliders = st.after.pieces(PieceType::BISHOP, s) | st.after.pieces(PieceType::ROOK, s) |
                                 st.after.pieces(PieceType::QUEEN, s);
        std::vector<int> attack;
        std::vector<int> check;
        std::vector<int> lines = squares_of(sliders);
        sort_relative(lines, s);
        for (const int l : lines) {
            if (l == st.dest) continue;
            const PieceType lt = st.after.at(Square(l)).type();
            for (const Direction d : rays_of(lt)) {
                const RayHits h = walk(st.after, l, d, st.from);
                if (!h.via_crossed || h.first < 0) continue;
                const Piece x = st.after.at(Square(h.first));
                if (x.color() != e || attackers_of(st.before, s, h.first).check(l)) continue;
                const bool king = x.type() == PieceType::KING;
                const bool qualifies = king || value_of(x.type()) > value_of(lt) ||
                                       (x.type() != PieceType::PAWN && !defended(st.after, e, h.first));
                if (!qualifies) continue;
                // Exploited: S takes X at its next or second next move, or captures anything right after a
                // discovered check (a discovered check that only drives the king is a discovered check only).
                const bool exploited = king ? has_step(k + 2) && steps_[k + 2].capture : captured_soon(k, h.first);
                if (attack.empty() && exploited) attack = {l, h.first, st.from};
                if (king && check.empty()) check = {l, h.first, st.from};
            }
        }
        if (!attack.empty() && confirms(k, 200)) add(MotifKind::DISCOVERED_ATTACK, k, attack);
        if (!check.empty() && confirms(k, 100)) add(MotifKind::DISCOVERED_CHECK, k, check);
    }

    void double_check(int k) {
        const Step& st = steps_[k];
        std::vector<int> checkers = squares_of(st.after.checkers());
        if (checkers.size() < 2) return;
        sort_relative(checkers, st.side);
        checkers.push_back(st.after.kingSq(~st.side).index());
        add(MotifKind::DOUBLE_CHECK, k, checkers);
    }

    void removal_of_defender(int k) {
        const Step& st = steps_[k];
        if (!st.capture || !has_step(k + 2)) return;
        const Step& next = steps_[k + 2];
        if (!next.capture) return;
        const Color e = ~st.side;
        const int x = next.captured_sq;
        const Piece target = st.before.at(Square(x));
        if (x == st.captured_sq || target == Piece::NONE || target.color() != e || target.type() == PieceType::KING)
            return;
        if (!piece_attacks(st.before, st.captured_sq).check(x)) return;
        if (value_of(st.moved) < value_of(st.captured)) return;  // winning the defender outright is not the point
        // A king that collects a defender, a pawn as the defender, or a capture with check (the tempo of the check
        // wins X, not the missing defender) is not the motif.
        if (st.moved == PieceType::KING || st.captured == PieceType::PAWN || st.after.inCheck()) return;
        if (attackers_of(st.before, e, x) != Bitboard::fromSquare(st.captured_sq)) return;
        if (confirms(k, 200)) add(MotifKind::REMOVAL_OF_DEFENDER, k, {st.captured_sq, x});
    }

    void deflection(int k) {
        const Step& st = steps_[k];
        if (!has_step(k + 2)) return;
        const Step& reply = steps_[k + 1];
        const Step& next = steps_[k + 2];
        // A forcing move (a check or a capture); a king that takes the sacrifice is attracted, not deflected.
        if (!st.after.inCheck() && !(reply.capture && reply.captured_sq == st.dest)) return;
        if (reply.moved == PieceType::KING && reply.capture && reply.captured_sq == st.dest) return;
        const int z = next.dest;
        if (z == st.dest || z == reply.dest) return;
        if (!piece_attacks(reply.before, reply.from).check(z) || piece_attacks(reply.after, reply.dest).check(z))
            return;
        if (!next.capture && (reply.moved == PieceType::KING || !checkmated(next.after))) return;
        if (confirms(k, 200)) add(MotifKind::DEFLECTION, k, {st.dest, z});
    }

    void attraction(int k) {
        const Step& st = steps_[k];
        if (!has_step(k + 2)) return;
        const Step& reply = steps_[k + 1];
        const Step& next = steps_[k + 2];
        if (!reply.capture || reply.captured_sq != st.dest) return;
        bool exploited = false;
        if (reply.moved == PieceType::KING)
            exploited = next.after.inCheck();
        else if (reply.moved == PieceType::QUEEN)
            exploited = piece_attacks(next.after, next.dest).check(st.dest);
        if (exploited && confirms(k, 200)) add(MotifKind::ATTRACTION, k, {st.dest});
    }

    // A square is lost for a piece worth `v` when S attacks it with something cheaper, or attacks it undefended.
    [[nodiscard]] static bool lost(const Board& b, Color s, int sq, int v) {
        if (!defended(b, s, sq)) return false;
        return min_attacker_value(b, s, sq) < v || !defended(b, ~s, sq);
    }

    void trapped_piece(int k) {
        const Step& st = steps_[k];
        const Color s = st.side;
        const Color e = ~s;
        if (st.after.inCheck()) return;
        const Bitboard pieces = st.after.pieces(PieceType::KNIGHT, e) | st.after.pieces(PieceType::BISHOP, e) |
                                st.after.pieces(PieceType::ROOK, e) | st.after.pieces(PieceType::QUEEN, e);
        std::vector<int> candidates = squares_of(pieces);
        sort_relative(candidates, s);
        Movelist legal;
        movegen::legalmoves(legal, st.after);
        for (const int x : candidates) {
            const PieceType pt = st.after.at(Square(x)).type();
            if (std::find(trapped_.begin(), trapped_.end(), std::pair(x, static_cast<int>(pt))) != trapped_.end())
                continue;  // reported at an earlier ply
            const int v = value_of(pt);
            if (!lost(st.after, s, x, v)) continue;
            if (st.before.at(Square(x)) == st.after.at(Square(x)) && defended(st.before, s, x))
                continue;  // already attacked
            bool escape = false;
            int moves = 0;
            for (const Move& m : legal) {
                if (m.from().index() != x) continue;
                ++moves;
                Board b = st.after;
                b.makeMove(m);
                if (!lost(b, s, m.to().index(), v)) {
                    escape = true;
                    break;
                }
            }
            // A piece without a legal move is pinned or simply hanging, not trapped.
            if (escape || moves == 0 || !confirms(k, 200)) continue;
            // The piece is taken at S's next move, where it stands or where it went.
            if (!has_step(k + 2)) continue;
            const int there = has_step(k + 1) && steps_[k + 1].from == x ? steps_[k + 1].dest : x;
            if (!steps_[k + 2].capture || steps_[k + 2].captured_sq != there) continue;
            trapped_.emplace_back(x, static_cast<int>(pt));
            add(MotifKind::TRAPPED_PIECE, k, {x});
            return;
        }
    }

    void mates(int k) {
        if (k != last_) return;
        const Step& st = steps_[k];
        const Board& b = st.after;
        if (!checkmated(b)) return;
        const Color e = ~st.side;
        const int king = b.kingSq(e).index();
        std::vector<int> checkers = squares_of(b.checkers());
        sort_relative(checkers, st.side);
        const bool moved_checks = std::find(checkers.begin(), checkers.end(), st.dest) != checkers.end();
        const int mating = moved_checks ? st.dest : checkers.front();
        add(MotifKind::MATE, k, {king, mating});

        const int back = e == Color::WHITE ? 0 : 7;
        if ((king >> 3) == back) {
            int rank_checker = -1;
            for (const int c : checkers) {
                const PieceType pt = b.at(Square(c)).type();
                const bool adjacent = attacks::king(Square(king)).check(c);
                if ((pt == PieceType::ROOK || pt == PieceType::QUEEN) && (c >> 3) == back && !adjacent)
                    rank_checker = c;
            }
            const int second = e == Color::WHITE ? 1 : 6;
            bool blocked = rank_checker >= 0;
            bool occupied = false;
            for (int f = (king & 7) - 1; f <= (king & 7) + 1 && blocked; ++f) {
                if (f < 0 || f > 7) continue;
                const int sq = second * 8 + f;
                const Piece p = b.at(Square(sq));
                const bool own = p != Piece::NONE && p.color() == e;
                occupied = occupied || own;
                blocked = own;
            }
            if (blocked && occupied) add(MotifKind::BACK_RANK_MATE, k, {king, rank_checker});
        }

        if (checkers.size() == 1 && b.at(Square(checkers.front())).type() == PieceType::KNIGHT) {
            bool smothered = true;
            for (const int sq : squares_of(attacks::king(Square(king)))) {
                const Piece p = b.at(Square(sq));
                smothered = smothered && p != Piece::NONE && p.color() == e;
            }
            if (smothered) add(MotifKind::SMOTHERED_MATE, k, {king, checkers.front()});
        }
    }

    // E has just captured on c with the line's first move; S could take back at once but plays a check or a capture
    // elsewhere first, and takes back on c with its next move. Deeper in a line the same pattern is usually part of
    // a combination, and a take-back two moves later rarely is the point.
    void intermezzo(int k) {
        if (k != 1) return;
        const Step& prev = steps_[0];
        const Step& st = steps_[1];
        if (!prev.capture) return;
        const int c = prev.dest;
        if (st.capture && st.captured_sq == c) return;  // the plain recapture
        if (!st.capture && !st.after.inCheck()) return;
        Movelist replies;
        movegen::legalmoves(replies, prev.after);
        const bool could_take_back =
            std::any_of(replies.begin(), replies.end(), [&](const Move& m) { return m.to().index() == c; });
        if (!could_take_back) return;
        // E takes a quiet checking piece: a sacrifice that drew a defender of c away is a deflection.
        if (!st.capture && has_step(2) && steps_[2].capture && steps_[2].captured_sq == st.dest) return;
        const bool back = has_step(3) && steps_[3].capture && steps_[3].captured_sq == c;
        if (back && confirms(k, 100)) add(MotifKind::INTERMEZZO, k, {st.dest, c});
    }

    // S captures on c; E takes back with a piece that stood between a bishop, rook or queen L of S and c; L takes
    // on c through the square that piece left: L attacked c through an enemy piece.
    void x_ray(int k) {
        const Step& st = steps_[k];
        if (!has_step(k + 2)) return;
        const Step& reply = steps_[k + 1];
        const Step& next = steps_[k + 2];
        const int c = st.dest;
        if (!reply.capture || reply.dest != c || reply.moved == PieceType::KING) return;
        if (!next.capture || next.dest != c || next.from == st.dest || !is_slider(next.moved)) return;
        if (!between(next.from, c, reply.from)) return;
        if (confirms(k, 100)) add(MotifKind::X_RAY, k, {next.from, c, reply.from});
    }

    // An E piece D guards two pieces: S takes one of them on x with a more valuable piece (a plain trade is not the
    // point), D takes back there and no longer guards the other one (on y), which only D guarded and S then takes.
    void overloaded_defender(int k) {
        const Step& st = steps_[k];
        if (!st.capture || !has_step(k + 2) || value_of(st.moved) <= value_of(st.captured)) return;
        const Step& reply = steps_[k + 1];
        const Step& next = steps_[k + 2];
        const Color e = ~st.side;
        const int x = st.dest;
        const int d = reply.from;
        if (!reply.capture || reply.dest != x || !next.capture) return;
        const int y = next.captured_sq;
        const Piece target = st.before.at(Square(y));
        if (y == x || target == Piece::NONE || target.color() != e || target.type() == PieceType::KING) return;
        if (!piece_attacks(st.before, d).check(x) || attackers_of(st.before, e, y) != Bitboard::fromSquare(d)) return;
        if (piece_attacks(reply.after, x).check(y)) return;  // D still guards y from x
        if (confirms(k, 200)) add(MotifKind::OVERLOADED_DEFENDER, k, {d, x, y});
    }

    std::vector<Step> steps_;
    Board final_;
    bool final_mate_ = false;
    int examined_ = 0;
    int last_ = -1;
    std::vector<Motif> found_;
    std::vector<std::pair<int, int>> trapped_;  // (square, piece type) already reported as trapped
};

}  // namespace

std::vector<Motif> detect_motifs(const Board& start, const std::vector<Move>& line) {
    if (line.empty()) return {};
    return Detector(start, line).run();
}

void write_motifs(JsonWriter& w, const Board& start, const std::vector<Move>& line, const std::vector<Motif>& motifs,
                  bool chess960) {
    std::vector<Board> boards{start};
    for (const Move& m : line) {
        boards.push_back(boards.back());
        boards.back().makeMove(m);
    }
    w.begin_array();
    for (const Motif& m : motifs) {
        w.begin_object()
            .field("motif", MOTIF_NAMES[static_cast<std::size_t>(m.kind)])
            .field("ply", m.ply)
            .field("side", m.side == Color::WHITE ? "white" : "black")
            .field("move", uci::moveToUci(m.move, chess960))
            .field("san", uci::moveToSan(boards[static_cast<std::size_t>(m.ply)], m.move))
            .key("squares")
            .begin_array();
        for (const Square& sq : m.squares) w.value(static_cast<std::string>(sq));
        w.end_array().key("pieces").begin_array();
        for (const Piece& p : m.pieces) {
            if (p == Piece::NONE) {
                w.null();
                continue;
            }
            const char letter = "pnbrqk"[static_cast<int>(p.type())];
            const std::string text(1, p.color() == Color::WHITE ? static_cast<char>(letter - 'a' + 'A') : letter);
            w.value(text);
        }
        w.end_array().end_object();
    }
    w.end_array();
}

}  // namespace regence
