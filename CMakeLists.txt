cmake_minimum_required(VERSION 3.24)

# The single version source is the VERSION file (pyproject.toml and regence_sdk.__version__ are checked against it).
file(STRINGS VERSION REGENCE_VERSION_STRING LIMIT_COUNT 1)
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS VERSION)
if(NOT REGENCE_VERSION_STRING MATCHES "^[0-9]+\.[0-9]+\.[0-9]+$")
    message(FATAL_ERROR "VERSION must hold X.Y.Z, found '${REGENCE_VERSION_STRING}'")
endif()

project(regence_engine VERSION ${REGENCE_VERSION_STRING} LANGUAGES C CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
    set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()

# ---------------------------------------------------------------------------
# Unified output directory: the binary always lands in <build>/bin, for
# single-config (Ninja/Makefiles) and multi-config (Visual Studio) generators.
# ---------------------------------------------------------------------------
set(CMAKE_RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/bin)
foreach(cfg Release Debug RelWithDebInfo MinSizeRel)
    string(TOUPPER ${cfg} CFG_UPPER)
    set(CMAKE_RUNTIME_OUTPUT_DIRECTORY_${CFG_UPPER} ${CMAKE_BINARY_DIR}/bin)
endforeach()

# ---------------------------------------------------------------------------
# Disservin/chess-library (MIT) - single header, pinned to an exact commit.
# ---------------------------------------------------------------------------
include(FetchContent)
FetchContent_Declare(
    chess_library
    GIT_REPOSITORY https://github.com/Disservin/chess-library.git
    GIT_TAG        f18bea612c553fd331ddabe979a89f07eb577af9
    GIT_SHALLOW    FALSE
)
FetchContent_MakeAvailable(chess_library)

# ---------------------------------------------------------------------------
# jdart1/Fathom (MIT) - Syzygy tablebase probing, C99, pinned to an exact commit. The repository has no
# CMakeLists.txt, so MakeAvailable only downloads it; the library target is defined here.
# ---------------------------------------------------------------------------
FetchContent_Declare(
    fathom
    GIT_REPOSITORY https://github.com/jdart1/Fathom.git
    GIT_TAG        c9c6fef0dddc05d2e242c183acf5833149ab676d
    GIT_SHALLOW    FALSE
)
FetchContent_MakeAvailable(fathom)
add_library(fathom STATIC ${fathom_SOURCE_DIR}/src/tbprobe.c)
set_target_properties(fathom PROPERTIES C_STANDARD 11 C_STANDARD_REQUIRED ON C_EXTENSIONS ON)
# A system include directory, and no warnings for code that is not ours (like chess.hpp).
target_include_directories(fathom SYSTEM PUBLIC ${fathom_SOURCE_DIR}/src)
target_compile_options(fathom PRIVATE "$<$<C_COMPILER_ID:MSVC>:/W0>" "$<$<NOT:$<C_COMPILER_ID:MSVC>>:-w>")

# ---------------------------------------------------------------------------
# Engine core (everything but main) as a library, shared by the engine and the fuzz targets.
# ---------------------------------------------------------------------------
add_library(regence_core STATIC
    core/src/evaluator.cpp
    core/src/search.cpp
    core/src/uci_ext.cpp
    core/src/uci_options.cpp
    core/src/uci_position.cpp
    core/src/uci_analysis.cpp
    core/src/uci_bot.cpp
    core/src/uci_tools.cpp
    core/src/uci_parse.cpp
    core/src/analysis.cpp
    core/src/motifs.cpp
    core/src/personality_json.cpp
    core/src/json_writer.cpp
    core/src/diagnostics.cpp
    core/src/json.cpp
    core/src/tablebase.cpp
    core/src/book.cpp
)
target_include_directories(regence_core PUBLIC
    ${CMAKE_CURRENT_SOURCE_DIR}/core/include
)
# chess.hpp is treated as a system header so its warnings do not drown ours.
target_include_directories(regence_core SYSTEM PUBLIC
    ${chess_library_SOURCE_DIR}/include
)

find_package(Threads REQUIRED)
target_compile_definitions(regence_core PUBLIC REGENCE_VERSION="${REGENCE_VERSION_STRING}")
target_link_libraries(regence_core PUBLIC Threads::Threads fathom)

add_executable(regence_engine core/src/main.cpp)
target_link_libraries(regence_engine PRIVATE regence_core)

# C++ self-tests of the core as a library (tests/cpp/, run by tests/test_cpp_selftest.py): no framework, exit code 0
# and a final "selftest ok <n> checks" line on success.
add_executable(regence_selftest tests/cpp/evaluator_instances.cpp)
target_link_libraries(regence_selftest PRIVATE regence_core)

# C++ unit tests (tests/cpp/unit_*.cpp, doctest, run by tests/test_cpp_unit.py). doctest (MIT, single header
# doctest/doctest.h) is pinned to the commit of release v2.5.3, fetched with git like chess-library (the CMake of
# WinLibs has no CA bundle for HTTPS downloads); a test dependency, never shipped. SOURCE_SUBDIR names a directory
# without CMakeLists.txt, so only the header is used and doctest's own build is not configured.
option(REGENCE_UNIT_TESTS "Build the C++ unit tests (regence_unit, doctest)" ON)
if(REGENCE_UNIT_TESTS)
    FetchContent_Declare(
        doctest
        GIT_REPOSITORY https://github.com/doctest/doctest.git
        GIT_TAG        2d0a9359a60c51affe2a9bebb1be1dca47868151
        GIT_SHALLOW    FALSE
        SOURCE_SUBDIR  header-only
    )
    FetchContent_MakeAvailable(doctest)
    add_executable(regence_unit
        tests/cpp/unit_main.cpp
        tests/cpp/unit_json_writer.cpp
        tests/cpp/unit_parse.cpp
        tests/cpp/unit_engine.cpp
        tests/cpp/unit_bot.cpp
        tests/cpp/unit_motifs.cpp
    )
    target_link_libraries(regence_unit PRIVATE regence_core)
    target_include_directories(regence_unit SYSTEM PRIVATE ${doctest_SOURCE_DIR}/doctest)
    # The shipped opening book, for the book lookup tests.
    target_compile_definitions(regence_unit PRIVATE REGENCE_SOURCE_DIR="${CMAKE_CURRENT_SOURCE_DIR}")
endif()

set(REGENCE_MSVC "$<CXX_COMPILER_ID:MSVC>")
set(REGENCE_GCC_CLANG "$<OR:$<CXX_COMPILER_ID:GNU>,$<CXX_COMPILER_ID:Clang>>")
set(REGENCE_RELEASE "$<CONFIG:Release>")

# Distributed binaries (CI, releases) must run on any reasonably modern x86-64 CPU, not only on the build
# machine: REGENCE_PORTABLE targets x86-64-v3 (AVX2, BMI2, FMA; Intel Haswell / AMD Excavator, 2013-2015+).
option(REGENCE_PORTABLE "Target x86-64-v3 instead of -march=native (for distributed binaries)" OFF)
if(REGENCE_PORTABLE)
    set(REGENCE_GCC_ARCH "-march=x86-64-v3")
else()
    set(REGENCE_GCC_ARCH "-march=native")
endif()

# Sanitizers for CI (GCC/Clang), e.g. -DREGENCE_SANITIZE=address,undefined. Never for release binaries.
set(REGENCE_SANITIZE "" CACHE STRING "Comma-separated -fsanitize= list (empty: none)")

set(REGENCE_COMPILE_OPTIONS
    # Warnings (all configurations)
    "$<${REGENCE_MSVC}:/W4;/EHsc;/utf-8;/permissive->"
    "$<${REGENCE_GCC_CLANG}:-Wall;-Wextra;-Wpedantic>"
    # Optimisation (Release); MSVC's /arch:AVX2 is already the x86-64-v3 baseline
    "$<$<AND:${REGENCE_MSVC},${REGENCE_RELEASE}>:/O2;/Ob2;/Oi;/Ot;/arch:AVX2>"
    "$<$<AND:${REGENCE_GCC_CLANG},${REGENCE_RELEASE}>:-O3;${REGENCE_GCC_ARCH};-funroll-loops>"
)
# Fathom gets the same release optimisation and target CPU (hardware popcount), never our warning flags.
target_compile_options(fathom PRIVATE
    "$<$<AND:$<C_COMPILER_ID:GNU,Clang>,${REGENCE_RELEASE}>:-O3;${REGENCE_GCC_ARCH}>"
    "$<$<AND:$<C_COMPILER_ID:MSVC>,${REGENCE_RELEASE}>:/O2;/arch:AVX2>"
)
foreach(target regence_core regence_engine)
    target_compile_options(${target} PRIVATE ${REGENCE_COMPILE_OPTIONS})
    if(MSVC)
        target_compile_definitions(${target} PRIVATE NOMINMAX _CRT_SECURE_NO_WARNINGS)
    endif()
endforeach()
if(REGENCE_UNIT_TESTS)
    target_compile_options(regence_unit PRIVATE ${REGENCE_COMPILE_OPTIONS})  # warning-free like the core
endif()

if(REGENCE_SANITIZE)
    if(NOT CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
        message(FATAL_ERROR "REGENCE_SANITIZE needs GCC or Clang")
    endif()
    # PUBLIC: every executable linking the core is instrumented and links the sanitizer runtime.
    target_compile_options(regence_core PUBLIC -fsanitize=${REGENCE_SANITIZE} -fno-omit-frame-pointer
                                               -fno-sanitize-recover=all)
    target_link_options(regence_core PUBLIC -fsanitize=${REGENCE_SANITIZE})
endif()

# Line coverage of the core (GCC/Clang --coverage, read by gcovr; docs/GUIDE.md §5.2.2). A separate build directory,
# never for release binaries; PUBLIC so the engine, the unit tests and the self-test are all measured.
option(REGENCE_COVERAGE "Instrument the core for line coverage (gcov)" OFF)
if(REGENCE_COVERAGE)
    if(NOT CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
        message(FATAL_ERROR "REGENCE_COVERAGE needs GCC or Clang")
    endif()
    # Atomic counters: the search runs on a worker thread next to the protocol thread, and plain counters race
    # (gcov then reports negative hit counts, GCC bug 68080).
    target_compile_options(regence_core PUBLIC --coverage -fprofile-update=atomic)
    target_link_options(regence_core PUBLIC --coverage)
endif()

# MinGW: embed libstdc++ / libgcc / libwinpthread so the .exe has no DLL
# dependencies and starts cleanly from Python subprocesses.
if(MINGW OR (WIN32 AND CMAKE_CXX_COMPILER_ID STREQUAL "GNU"))
    target_link_options(regence_engine PRIVATE -static)
    target_link_options(regence_selftest PRIVATE -static)
    if(REGENCE_UNIT_TESTS)
        target_link_options(regence_unit PRIVATE -static)
    endif()
elseif(REGENCE_PORTABLE AND CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    # Distributed Linux builds: embed the C++ runtime so only glibc is needed at run time
    # (fully static glibc is discouraged: NSS/locale problems). See CLAUDE.md §3.
    target_link_options(regence_engine PRIVATE -static-libstdc++ -static-libgcc)
endif()

# ---------------------------------------------------------------------------
# Fuzz targets (fuzz/): libFuzzer with Clang (-DREGENCE_LIBFUZZER=ON), otherwise a standalone driver
# that replays a corpus and runs a seeded mutation loop (works with GCC/MinGW).
# ---------------------------------------------------------------------------
option(REGENCE_FUZZ "Build the fuzz targets" OFF)
option(REGENCE_LIBFUZZER "Link the fuzz targets with libFuzzer (Clang only)" OFF)
if(REGENCE_FUZZ)
    # Keep assert() active in the fuzz build (chess-library's own checks become findings too).
    target_compile_options(regence_core PUBLIC -UNDEBUG)
    if(REGENCE_LIBFUZZER)
        # Coverage instrumentation for the engine code too, not only for the target's own file.
        target_compile_options(regence_core PRIVATE -fsanitize=fuzzer-no-link)
    else()
        # Bounds-checked standard containers in the whole fuzz build stand in for AddressSanitizer
        # where it is unavailable (MinGW). Use a separate build directory for fuzzing.
        target_compile_definitions(regence_core PUBLIC _GLIBCXX_ASSERTIONS)
    endif()
    foreach(name json uci book)
        set(target fuzz_${name})
        add_executable(${target} fuzz/fuzz_${name}.cpp)
        target_link_libraries(${target} PRIVATE regence_core)
        target_compile_options(${target} PRIVATE ${REGENCE_COMPILE_OPTIONS})
        if(REGENCE_LIBFUZZER)
            target_compile_options(${target} PRIVATE -fsanitize=fuzzer)
            target_link_options(${target} PRIVATE -fsanitize=fuzzer)
        else()
            target_sources(${target} PRIVATE fuzz/standalone_main.cpp)
        endif()
        if(MINGW OR (WIN32 AND CMAKE_CXX_COMPILER_ID STREQUAL "GNU"))
            target_link_options(${target} PRIVATE -static)
        endif()
    endforeach()
endif()
