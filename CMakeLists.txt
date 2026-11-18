cmake_minimum_required(VERSION 3.24)

project(regence_engine VERSION 0.1.0 LANGUAGES CXX)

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

add_executable(regence_engine
    core/src/main.cpp
    core/src/evaluator.cpp
    core/src/search.cpp
    core/src/uci_ext.cpp
    core/src/diagnostics.cpp
    core/src/json.cpp
)

target_include_directories(regence_engine PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/core/include
)
# chess.hpp is treated as a system header so its warnings do not drown ours.
target_include_directories(regence_engine SYSTEM PRIVATE
    ${chess_library_SOURCE_DIR}/include
)

find_package(Threads REQUIRED)
target_link_libraries(regence_engine PRIVATE Threads::Threads)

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

target_compile_options(regence_engine PRIVATE
    # Warnings (all configurations)
    "$<${REGENCE_MSVC}:/W4;/EHsc;/utf-8;/permissive->"
    "$<${REGENCE_GCC_CLANG}:-Wall;-Wextra;-Wpedantic>"
    # Optimisation (Release); MSVC's /arch:AVX2 is already the x86-64-v3 baseline
    "$<$<AND:${REGENCE_MSVC},${REGENCE_RELEASE}>:/O2;/Ob2;/Oi;/Ot;/arch:AVX2>"
    "$<$<AND:${REGENCE_GCC_CLANG},${REGENCE_RELEASE}>:-O3;${REGENCE_GCC_ARCH};-funroll-loops>"
)

if(MSVC)
    target_compile_definitions(regence_engine PRIVATE NOMINMAX _CRT_SECURE_NO_WARNINGS)
endif()

# MinGW: embed libstdc++ / libgcc / libwinpthread so the .exe has no DLL
# dependencies and starts cleanly from Python subprocesses.
if(MINGW OR (WIN32 AND CMAKE_CXX_COMPILER_ID STREQUAL "GNU"))
    target_link_options(regence_engine PRIVATE -static)
elseif(REGENCE_PORTABLE AND CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    # Distributed Linux builds: embed the C++ runtime so only glibc is needed at run time
    # (fully static glibc is discouraged: NSS/locale problems). See CLAUDE.md §3.
    target_link_options(regence_engine PRIVATE -static-libstdc++ -static-libgcc)
endif()
