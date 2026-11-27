#include "uci_ext.hpp"

// Bot commands (ARCHITECTURE.md §5, §6): `set_personality`, the human opening book (`book`, book moves in bot mode)
// and `bot_sample`, the parity check of the one portable sampler (bot_sampler.hpp) against the SDK.

#include <algorithm>
#include <cctype>
#include <cmath>
#include <optional>
#include <string_view>
#include <utility>

#include "json.hpp"
#include "json_writer.hpp"
#include "personality_json.hpp"
#include "uci_parse.hpp"

namespace regence {

using namespace chess;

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
    JsonWriter w;
    w.begin_object().field("loaded", book_.loaded());
    if (!book_.loaded()) {
        w.key("band").null().field("total", 0).key("moves").begin_array().end_array().end_object();
        emit("book " + w.str());
        return;
    }
    const int band = book_.band_of(elo);
    const std::vector<BookMove> moves = book_.moves(board_, band);
    std::uint64_t total = 0;
    for (const BookMove& m : moves) total += m.count;
    w.field("band", book_.bounds()[static_cast<std::size_t>(band)]).field("total", total).key("moves").begin_array();
    for (const BookMove& m : moves) {
        w.begin_object()
            .field("move", move_str(m.move))
            .field("san", uci::moveToSan(board_, m.move))
            .field("count", m.count)
            .end_object();
    }
    w.end_array().end_object();
    emit("book " + w.str());
}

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
    JsonWriter w;
    w.begin_object().key("weights").begin_array();
    for (const double weight : weights) w.exact(weight);
    w.end_array().key("draws").begin_array();
    for (long long k = 0; k < draws; ++k) {
        const double u = rng.uniform();
        w.begin_object().key("u").exact(u).field("choice", sample_index(weights, u)).end_object();
    }
    w.end_array().end_object();
    emit("bot_sample " + w.str());
}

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
    emit("personality " + personality_json(personality_));
}

}  // namespace regence
