#include <iostream>

#include "uci_ext.hpp"

int main(int argc, char** argv) {
    // Windows anonymous pipes are fully buffered: flush after every write so
    // Python's asyncio reader never waits on a partially filled buffer.
    std::cout << std::unitbuf;
    std::ios::sync_with_stdio(true);

    regence::UciEngine engine;

    // Commands passed on the command line run first, e.g.
    //   regence_engine.exe "position startpos" "perft 5" quit
    for (int i = 1; i < argc; ++i) {
        if (!engine.handle(argv[i])) return 0;
    }
    engine.loop(std::cin);
    return 0;
}
