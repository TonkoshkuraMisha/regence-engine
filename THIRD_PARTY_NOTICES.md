# Third-party notices

The `regence_engine` binary is statically linked and contains the following third-party code.

## chess-library

- Source: <https://github.com/Disservin/chess-library>, pinned to commit `f18bea612c553fd331ddabe979a89f07eb577af9` (fetched by CMake `FetchContent`)
- Used for: move generation, Zobrist hashing, FEN and SAN/UCI move notation (`chess.hpp`)

```
MIT License

Copyright (c) 2023 disservin

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Fathom

- Source: <https://github.com/jdart1/Fathom>, pinned to commit `c9c6fef0dddc05d2e242c183acf5833149ab676d` (fetched by CMake `FetchContent`)
- Used for: probing Syzygy endgame tablebases (`tbprobe.c`, compiled as C). The tables themselves are not distributed.

```
The MIT License (MIT)

Copyright (c) 2013-2018 Ronald de Man
Copyright (c) 2015 basil00
Copyright (c) 2016-2025 by Jon Dart

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## doctest (C++ unit tests only)

- Source: <https://github.com/doctest/doctest>, pinned to commit `2d0a9359a60c51affe2a9bebb1be1dca47868151`
  (release v2.5.3), fetched by CMake `FetchContent` when `REGENCE_UNIT_TESTS` is on
- Licence: MIT, Copyright (c) 2016-2023 Viktor Kirilov
- Used only by the test binary `regence_unit`; nothing of it is linked into the engine or shipped.

## GCC runtime (MinGW-w64 builds)

Static MinGW-w64 builds embed `libstdc++` and `libgcc` (GPLv3 with the **GCC Runtime Library Exception**, which permits distributing the compiled program under any licence) and `winpthreads` (MIT/BSD-style licence of the MinGW-w64 project).

## Python dependencies

The SDK depends at run time only on [pydantic](https://github.com/pydantic/pydantic) (MIT), installed separately by the package manager and not bundled.

## Lichess open database (human opening book)

`regence_sdk/books/human.rgbook` is built by `tools/book.py` from the first 2,000,000 games of
`lichess_db_standard_rated_2025-01.pgn.zst` from the [Lichess open database](https://database.lichess.org), released
under the [Creative Commons CC0](https://creativecommons.org/publicdomain/zero/1.0/) licence. The file holds move counts
only, no games or player names.

## Lichess puzzle and game databases (coaching golden set)

`tests/data/coach_golden.json` (test data, not part of the SDK package) holds positions and moves from the
[Lichess puzzle database](https://database.lichess.org/#puzzles) and from rated games of the
[Lichess open database](https://database.lichess.org), both released under the
[Creative Commons CC0](https://creativecommons.org/publicdomain/zero/1.0/) licence. It is built by
`tools/coachbench.py` and keeps puzzle ids, positions, moves, themes and ratings only, no player names.
`tests/data/motif_puzzles.json` (built by `tools/motifbench.py`) holds the same kind of data for 3,000 puzzles of
the same database: ids, positions, moves, themes and ratings.
