#pragma once

// The bot's portable sampler (ARCHITECTURE.md §5.5), shared with regence_sdk/bot_selector.py: SplitMix64 stream,
// §5.3 weights and an inverse CDF written out here, because std::discrete_distribution and
// std::uniform_real_distribution are implementation-defined. Keep both sides identical.

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <vector>

namespace regence {

// SplitMix64 (public domain; Steele, Lea, Flood 2014).
class BotRng {
   public:
    explicit BotRng(std::uint64_t seed = 0) : state_(seed) {}
    void seed(std::uint64_t s) { state_ = s; }
    std::uint64_t next() {
        state_ += 0x9E3779B97F4A7C15ULL;
        std::uint64_t z = state_;
        z = (z ^ (z >> 30U)) * 0xBF58476D1CE4E5B9ULL;
        z = (z ^ (z >> 27U)) * 0x94D049BB133111EBULL;
        return z ^ (z >> 31U);
    }
    // (x >> 11) * 2^-53: a double in [0, 1).
    double uniform() { return static_cast<double>(next() >> 11U) * 0x1.0p-53; }

   private:
    std::uint64_t state_;
};

inline constexpr double BOT_DETERMINISTIC_TEMPERATURE = 0.5;

// Unnormalised §5.3 weights in candidate order (best first): exp((E_i - E_1) / T), 0 beyond the cap; one-hot on the
// first best candidate when T <= 0.5.
inline std::vector<double> boltzmann_weights(const std::vector<int>& scores, double temperature, double cap) {
    std::vector<double> w(scores.size(), 0.0);
    if (scores.empty()) return w;
    const auto best_it = std::max_element(scores.begin(), scores.end());
    const int best = *best_it;
    if (temperature <= BOT_DETERMINISTIC_TEMPERATURE) {
        w[static_cast<std::size_t>(best_it - scores.begin())] = 1.0;
        return w;
    }
    for (std::size_t i = 0; i < scores.size(); ++i) {
        const double loss = static_cast<double>(best - scores[i]);
        w[i] = loss > cap ? 0.0 : std::exp(static_cast<double>(scores[i] - best) / temperature);
    }
    return w;
}

// The first index with a positive weight whose left-to-right cumulative sum exceeds u * total; floating-point
// leftovers fall to the last positive weight. Requires at least one positive weight.
inline std::size_t sample_index(const std::vector<double>& weights, double u) {
    double total = 0.0;
    std::size_t last_positive = 0;
    for (std::size_t i = 0; i < weights.size(); ++i) {
        total += weights[i];
        if (weights[i] > 0.0) last_positive = i;
    }
    const double target = u * total;
    double cumulative = 0.0;
    for (std::size_t i = 0; i < weights.size(); ++i) {
        cumulative += weights[i];
        if (weights[i] > 0.0 && target < cumulative) return i;
    }
    return last_positive;
}

}  // namespace regence
