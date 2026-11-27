#pragma once
// The JSON form of a Personality (ARCHITECTURE.md §6, `set_personality` / `personality`): validation of a partial
// document and the full effective personality as a reply. Command time only.

#include <string>

#include "json.hpp"
#include "personality.hpp"

namespace regence {

// Applies a set_personality document to `p` member by member. Returns false (with `err`) on the first violation;
// `p` may then be partly changed, so callers apply it to a copy.
[[nodiscard]] bool apply_personality(const json::Value& doc, Personality& p, std::string& err);

// The full effective personality: {"name","weights":{...},"ks_own","ks_enemy","contempt","bot":{...}}.
[[nodiscard]] std::string personality_json(const Personality& p);

}  // namespace regence
