#include "uci_ext.hpp"

// `uci` (the option list) and `setoption` (ARCHITECTURE.md §6.1).

#include <string>
#include <vector>

#include "tablebase.hpp"
#include "uci_parse.hpp"

namespace regence {

using namespace chess;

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
    emit("option name SyzygyPath type string default <empty>");
    emit("option name SyzygyProbeLimit type spin default " + std::to_string(MAX_TB_PIECES) + " min 0 max " +
         std::to_string(MAX_TB_PIECES));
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
    if (key == "syzygypath") {
        const int pieces = tb::init(value);
        emit("info string Syzygy tablebases: largest " + std::to_string(pieces) + " pieces");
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
    if (key == "syzygyprobelimit") {
        searcher_.set_tb_probe_limit(static_cast<int>(std::clamp<long long>(v, 0, MAX_TB_PIECES)));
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

}  // namespace regence
