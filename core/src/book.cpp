#include "book.hpp"

#include <algorithm>
#include <fstream>
#include <tuple>
#include <sstream>

namespace regence {

using namespace chess;

namespace {

constexpr std::string_view MAGIC = "RGNBOOK1";
constexpr std::size_t ENTRY_SIZE = 16;
constexpr std::uint16_t MAX_PROMOTION = 4;

template <typename T>
T read_le(std::string_view bytes, std::size_t pos) {
    std::uint64_t v = 0;
    for (std::size_t i = 0; i < sizeof(T); ++i)
        v |= static_cast<std::uint64_t>(static_cast<unsigned char>(bytes[pos + i])) << (8 * i);
    return static_cast<T>(v);
}

}  // namespace

std::uint64_t fnv1a64(std::string_view bytes) {
    std::uint64_t h = 0xcbf29ce484222325ULL;
    for (const char c : bytes) {
        h ^= static_cast<unsigned char>(c);
        h *= 0x100000001b3ULL;
    }
    return h;
}

std::uint64_t book_key(const Board& board) {
    const std::string fen = board.getFen();
    std::size_t end = 0;
    for (int field = 0; field < 4 && end != std::string::npos; ++field) end = fen.find(' ', end + (field ? 1 : 0));
    return fnv1a64(std::string_view(fen).substr(0, end));
}

std::string book_code_uci(std::uint16_t code) {
    const int promo = code >> 12;
    if (promo > MAX_PROMOTION) return "";
    auto square = [](int sq) {
        return std::string{static_cast<char>('a' + sq % 8), static_cast<char>('1' + sq / 8)};
    };
    std::string s = square(code & 63) + square((code >> 6) & 63);
    if (promo) s += "nbrq"[promo - 1];
    return s;
}

void Book::clear() {
    bounds_.clear();
    entries_.clear();
}

bool Book::load(const std::string& path, std::string& error) {
    clear();
    std::ifstream in(path, std::ios::binary);
    if (!in) {
        error = "cannot open " + path;
        return false;
    }
    std::ostringstream buf;
    buf << in.rdbuf();
    if (in.bad()) {
        error = "cannot read " + path;
        return false;
    }
    return parse(buf.str(), error);
}

bool Book::parse(std::string_view bytes, std::string& error) {
    clear();
    auto fail = [&](const std::string& why) {
        clear();
        error = why;
        return false;
    };
    if (bytes.size() < 12 || bytes.substr(0, MAGIC.size()) != MAGIC) return fail("not a book file (magic)");
    const auto band_count = read_le<std::uint32_t>(bytes, 8);
    if (band_count < 1 || band_count > MAX_BANDS) return fail("band count outside 1..16");
    const std::size_t head = 12 + 4 * static_cast<std::size_t>(band_count) + 12;
    if (bytes.size() < head) return fail("truncated header");
    std::vector<std::int32_t> bounds;
    for (std::uint32_t b = 0; b < band_count; ++b) {
        bounds.push_back(read_le<std::int32_t>(bytes, 12 + 4 * static_cast<std::size_t>(b)));
        if (b > 0 && bounds[b] <= bounds[b - 1]) return fail("band bounds are not strictly increasing");
    }
    const auto count = read_le<std::uint64_t>(bytes, head - 8);
    if (count > (bytes.size() - head) / ENTRY_SIZE || bytes.size() != head + count * ENTRY_SIZE)
        return fail("file size does not match the entry count");

    std::vector<Entry> entries;
    entries.reserve(count);
    for (std::uint64_t i = 0; i < count; ++i) {
        const std::size_t at = head + i * ENTRY_SIZE;
        const Entry e{read_le<std::uint64_t>(bytes, at), read_le<std::uint16_t>(bytes, at + 8),
                      read_le<std::uint8_t>(bytes, at + 10), read_le<std::uint32_t>(bytes, at + 12)};
        if (e.band >= band_count || e.count == 0 || read_le<std::uint8_t>(bytes, at + 11) != 0 ||
            (e.code >> 12) > MAX_PROMOTION)
            return fail("invalid entry " + std::to_string(i));
        if (!entries.empty()) {
            const Entry& p = entries.back();
            if (std::tie(e.key, e.band, e.code) <= std::tie(p.key, p.band, p.code))
                return fail("entries not sorted or duplicated at " + std::to_string(i));
        }
        entries.push_back(e);
    }
    bounds_ = std::move(bounds);
    entries_ = std::move(entries);
    return true;
}

int Book::band_of(int elo) const {
    int band = 0;
    for (std::size_t i = 0; i < bounds_.size(); ++i)
        if (elo >= bounds_[i]) band = static_cast<int>(i);
    return band;
}

std::vector<BookMove> Book::moves(const Board& board, int band) const {
    std::vector<BookMove> out;
    if (!loaded()) return out;
    const std::uint64_t key = book_key(board);
    auto it = std::lower_bound(entries_.begin(), entries_.end(), key,
                               [](const Entry& e, std::uint64_t k) { return e.key < k; });
    Movelist legal;
    movegen::legalmoves(legal, board);
    for (; it != entries_.end() && it->key == key; ++it) {
        if (it->band != band) continue;
        const std::string uci = book_code_uci(it->code);
        for (const Move& m : legal) {
            if (uci::moveToUci(m, false) == uci) {
                out.push_back({m, it->code, it->count});
                break;
            }
        }
    }
    std::stable_sort(out.begin(), out.end(), [](const BookMove& a, const BookMove& b) { return a.count > b.count; });
    return out;
}

}  // namespace regence
