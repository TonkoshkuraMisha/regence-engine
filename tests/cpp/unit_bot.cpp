// The bot's portable sampler (bot_sampler.hpp, ARCHITECTURE.md §5.3, §5.5): the SplitMix64 stream, the Boltzmann
// weights with the blunder cap, and the inverse CDF. The SDK has the same algorithm (regence_sdk/bot_selector.py).

#include <doctest.h>

#include <cmath>
#include <cstdint>
#include <vector>

#include "bot_sampler.hpp"
#include "personality.hpp"

using namespace regence;

TEST_CASE("SplitMix64 reference stream (same values as the SDK's SplitMix64)") {
    BotRng rng(0);
    CHECK(rng.next() == 0xE220A8397B1DCDAFULL);
    CHECK(rng.next() == 0x6E789E6AA1B965F4ULL);
    BotRng r42(42);
    CHECK(r42.uniform() == 0.7415648787718233);
    BotRng a(7), b(7);
    for (int i = 0; i < 100; ++i) CHECK(a.next() == b.next());
    a.seed(7);
    BotRng c(7);
    CHECK(a.next() == c.next());
}

TEST_CASE("uniform draws stay in [0, 1)") {
    BotRng rng(123);
    for (int i = 0; i < 10000; ++i) {
        const double u = rng.uniform();
        CHECK(u >= 0.0);
        CHECK(u < 1.0);
    }
}

TEST_CASE("Boltzmann weights: one-hot when cold, monotone in score, zero beyond the cap") {
    const std::vector<int> scores = {50, 80, 80, -300};
    const std::vector<double> cold = boltzmann_weights(scores, 0.5, 1000.0);
    CHECK(cold == std::vector<double>{0.0, 1.0, 0.0, 0.0});  // the first best candidate

    const std::vector<double> warm = boltzmann_weights(scores, 100.0, 200.0);
    CHECK(warm[1] == 1.0);
    CHECK(warm[2] == 1.0);
    CHECK(warm[0] == doctest::Approx(std::exp(-0.3)));
    CHECK(warm[3] == 0.0);  // loses 380 > cap 200
    CHECK(warm[0] < warm[1]);
    CHECK(boltzmann_weights({}, 100.0, 100.0).empty());
}

TEST_CASE("inverse CDF picks by cumulative weight and skips zero weights") {
    const std::vector<double> w = {0.0, 1.0, 0.0, 3.0, 0.0};
    CHECK(sample_index(w, 0.0) == 1);
    CHECK(sample_index(w, 0.2499) == 1);
    CHECK(sample_index(w, 0.25) == 3);
    CHECK(sample_index(w, 0.9999999) == 3);
    CHECK(sample_index({2.0}, 0.5) == 0);
}

TEST_CASE("sampled frequencies follow the weights") {
    const std::vector<double> w = {1.0, 2.0, 7.0};
    BotRng rng(2026);
    std::vector<int> hits(3, 0);
    const int draws = 100000;
    for (int i = 0; i < draws; ++i) ++hits[sample_index(w, rng.uniform())];
    CHECK(hits[0] / static_cast<double>(draws) == doctest::Approx(0.1).epsilon(0.05));
    CHECK(hits[1] / static_cast<double>(draws) == doctest::Approx(0.2).epsilon(0.05));
    CHECK(hits[2] / static_cast<double>(draws) == doctest::Approx(0.7).epsilon(0.05));
}

TEST_CASE("temperature grows as the Elo drops; the blunder cap is positive") {
    CHECK(effective_temperature(100, 1200, 0.5) > effective_temperature(100, 2400, 0.5));
    CHECK(effective_temperature(100, 1600, 1.0) >= effective_temperature(100, 1600, 0.0));
    CHECK(blunder_cap(1200, 0.5) > 0.0);
    CHECK(blunder_cap(1200, 0.5) >= blunder_cap(2600, 0.5));
}
