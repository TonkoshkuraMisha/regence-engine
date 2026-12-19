#pragma once
// Bot personality: HCE term multipliers, asymmetric attack/defence scaling,
// contempt, and the cognitive (Boltzmann) sampling parameters.

#include <algorithm>
#include <array>
#include <cmath>
#include <string>

#include "eval_trace.hpp"

namespace regence {

// Default base temperature T0 (ARCHITECTURE §5.3), centipawns at 2600 Elo: the same as the SDK's
// PersonalityProfile.base_temperature, so UCI_LimitStrength + UCI_Elo alone already weaken the bot.
inline constexpr int DEFAULT_BASE_TEMPERATURE = 10;

struct Personality {
    std::string name = "neutral";

    // Percentage multipliers per evaluation term (100 == objective HCE).
    std::array<int, TERM_NB> weights = {100, 100, 100, 100, 100, 100, 100, 100};

    // Asymmetric style knobs (percent). "Aggression" amplifies the pressure the
    // bot exerts (enemy king danger, the bot's own threats); "caution" amplifies
    // the danger the bot suffers (own king danger, opponent threats).
    int aggression = 100;
    int caution = 100;

    // Draw score in centipawns from the bot's perspective is -contempt.
    int contempt = 0;

    // Cognitive sampling parameters.
    bool bot_mode = false;
    int target_elo = 3200;
    int base_temperature = DEFAULT_BASE_TEMPERATURE;  // centipawns, at 2600 Elo and zero complexity; 0 = best move
    int bot_multipv = 6;
    unsigned seed = 0;  // 0 == non-deterministic

    // True when both personalities give every search the same scores: the fields that enter the evaluation or
    // the draw score. Name and bot-sampling fields act outside the search tree.
    [[nodiscard]] bool same_search_scores(const Personality& o) const {
        return weights == o.weights && aggression == o.aggression && caution == o.caution && contempt == o.contempt;
    }

    [[nodiscard]] bool is_neutral() const {
        return aggression == 100 && caution == 100 &&
               std::all_of(weights.begin(), weights.end(), [](int w) { return w == 100; });
    }
};

// Shared with regence_sdk/bot_selector.py - keep the formulas identical.
inline double elo_temperature_factor(int target_elo) {
    return std::pow(2.0, (2600.0 - static_cast<double>(target_elo)) / 400.0);
}

inline double effective_temperature(int base_temperature, int target_elo, double complexity) {
    return static_cast<double>(base_temperature) * elo_temperature_factor(target_elo) * (1.0 + complexity);
}

// Largest centipawn loss vs. the best candidate that a player of this Elo can
// plausibly choose; grows with tactical complexity.
inline double blunder_cap(int target_elo, double complexity) {
    const double base = 100.0 + std::max(0.0, 2800.0 - static_cast<double>(target_elo)) * 0.35;
    return base * (0.5 + complexity);
}

}  // namespace regence
