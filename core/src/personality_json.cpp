#include "personality_json.hpp"

#include <algorithm>
#include <cstddef>

#include "eval_trace.hpp"
#include "json_writer.hpp"

namespace regence {

namespace {

// Reads an integer field in [lo, hi]; on failure sets `err`.
bool read_int(const json::Value& v, const std::string& path, long long lo, long long hi, int& out, std::string& err) {
    if (v.type != json::Value::Type::Number || !v.integral) {
        err = "'" + path + "' must be an integer in [" + std::to_string(lo) + ", " + std::to_string(hi) + "], got " +
              (v.type == json::Value::Type::Number ? "a non-integer number" : std::string("a ") + v.type_name());
        return false;
    }
    if (!v.fits_int64 || v.integer < lo || v.integer > hi) {
        err = "'" + path + "' must be an integer in [" + std::to_string(lo) + ", " + std::to_string(hi) + "]";
        return false;
    }
    out = static_cast<int>(v.integer);
    return true;
}

bool require_object(const json::Value& v, const std::string& path, std::string& err) {
    if (v.type == json::Value::Type::Object) return true;
    err = "'" + path + "' must be an object, got a " + v.type_name();
    return false;
}

bool apply_name(const json::Value& v, Personality& p, std::string& err) {
    if (v.type != json::Value::Type::String) {
        err = std::string("'name' must be a string, got a ") + v.type_name();
        return false;
    }
    const bool printable = std::all_of(v.string.begin(), v.string.end(), [](char c) {
        return static_cast<unsigned char>(c) > 0x20 && static_cast<unsigned char>(c) < 0x7F;
    });
    if (v.string.empty() || v.string.size() > 64 || !printable) {
        err = "'name' must be 1-64 printable ASCII characters without spaces";
        return false;
    }
    p.name = v.string;
    return true;
}

bool apply_weights(const json::Value& v, Personality& p, std::string& err) {
    if (!require_object(v, "weights", err)) return false;
    for (const json::Member& w : v.object) {
        const auto it = std::find(TERM_NAMES.begin(), TERM_NAMES.end(), w.key);
        if (it == TERM_NAMES.end()) {
            err = "unknown key 'weights." + w.key + "'";
            return false;
        }
        const auto term = static_cast<std::size_t>(it - TERM_NAMES.begin());
        if (!read_int(w.value, "weights." + w.key, 0, 400, p.weights[term], err)) return false;
    }
    return true;
}

bool apply_bot(const json::Value& v, Personality& p, std::string& err) {
    if (!require_object(v, "bot", err)) return false;
    for (const json::Member& b : v.object) {
        if (b.key == "enabled") {
            if (b.value.type != json::Value::Type::Bool) {
                err = std::string("'bot.enabled' must be a boolean, got a ") + b.value.type_name();
                return false;
            }
            p.bot_mode = b.value.boolean;
        } else if (b.key == "target_elo") {
            if (!read_int(b.value, "bot.target_elo", 400, 3200, p.target_elo, err)) return false;
        } else if (b.key == "temperature") {
            if (!read_int(b.value, "bot.temperature", 0, 1000, p.base_temperature, err)) return false;
        } else if (b.key == "multipv") {
            if (!read_int(b.value, "bot.multipv", 1, 32, p.bot_multipv, err)) return false;
        } else if (b.key == "seed") {
            int seed = 0;
            if (!read_int(b.value, "bot.seed", 0, 2147483647, seed, err)) return false;
            p.seed = static_cast<unsigned>(seed);
        } else {
            err = "unknown key 'bot." + b.key + "'";
            return false;
        }
    }
    return true;
}

}  // namespace

bool apply_personality(const json::Value& doc, Personality& p, std::string& err) {
    if (doc.type != json::Value::Type::Object) {
        err = std::string("expected a JSON object, got a ") + doc.type_name();
        return false;
    }
    for (const json::Member& m : doc.object) {
        const json::Value& v = m.value;
        bool ok = true;
        if (m.key == "name") {
            ok = apply_name(v, p, err);
        } else if (m.key == "weights") {
            ok = apply_weights(v, p, err);
        } else if (m.key == "ks_own") {
            ok = read_int(v, "ks_own", 0, 400, p.caution, err);
        } else if (m.key == "ks_enemy") {
            ok = read_int(v, "ks_enemy", 0, 400, p.aggression, err);
        } else if (m.key == "contempt") {
            ok = read_int(v, "contempt", -500, 500, p.contempt, err);
        } else if (m.key == "bot") {
            ok = apply_bot(v, p, err);
        } else {
            err = "unknown key '" + m.key + "'";
            ok = false;
        }
        if (!ok) return false;
    }
    return true;
}

std::string personality_json(const Personality& p) {
    JsonWriter w;
    w.begin_object().field("name", p.name).key("weights").begin_object();
    for (std::size_t term = 0; term < TERM_NAMES.size(); ++term) w.field(TERM_NAMES[term], p.weights[term]);
    w.end_object()
        .field("ks_own", p.caution)
        .field("ks_enemy", p.aggression)
        .field("contempt", p.contempt)
        .key("bot")
        .begin_object()
        .field("enabled", p.bot_mode)
        .field("target_elo", p.target_elo)
        .field("temperature", p.base_temperature)
        .field("multipv", p.bot_multipv)
        .field("seed", p.seed)
        .end_object()
        .end_object();
    return w.str();
}

}  // namespace regence
