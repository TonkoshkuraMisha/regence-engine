#pragma once
// Process-wide diagnostics used by the test-suite to enforce engineering rules
// (e.g. "no heap allocation in the hot search loop", CLAUDE.md §3).

#include <cstdint>

namespace regence {

// Number of successful calls to the (replaced) global operator new / new[]
// since process start. Over-aligned allocations (std::align_val_t overloads)
// use the standard library's implementation and are not counted; the engine
// never requests over-aligned storage.
[[nodiscard]] std::uint64_t allocation_count() noexcept;

}  // namespace regence
