cmake_minimum_required(VERSION 3.22)
project(svtex CXX C)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(TP ${CMAKE_CURRENT_SOURCE_DIR}/third_party)

file(GLOB ASTC_SRC ${TP}/astcenc/astcenc_*.cpp)
file(GLOB_RECURSE T2D_SRC ${TP}/texture2ddecoder/*.cpp)
list(FILTER T2D_SRC EXCLUDE REGEX "(Texture2DDecoder|AssemblyInfo)\\.cpp$")
set(ETCPAK_SRC
    ${TP}/etcpak/ProcessRGB.cpp
    ${TP}/etcpak/Tables.cpp
    ${TP}/etcpak/Dither.cpp
    ${TP}/etcpak/ColorSpace.cpp
    ${TP}/etcpak/Debug.cpp)

add_library(svtex SHARED svtex.cpp ${ASTC_SRC} ${T2D_SRC} ${ETCPAK_SRC})
target_include_directories(svtex PRIVATE ${TP}/astcenc ${TP}/texture2ddecoder ${TP}/etcpak)
target_compile_definitions(svtex PRIVATE NDEBUG NO_GZIP
    ASTCENC_NEON=1 ASTCENC_SVE=0 ASTCENC_SSE=0 ASTCENC_AVX=0 ASTCENC_POPCNT=0 ASTCENC_F16C=0)
target_compile_options(svtex PRIVATE -O2 -fvisibility=hidden -Wno-everything)
target_link_options(svtex PRIVATE -Wl,--gc-sections -Wl,--exclude-libs,ALL -Wl,-z,max-page-size=16384)
