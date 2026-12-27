cmake_minimum_required(VERSION 3.15)
project(cutleaf LANGUAGES C CXX)
file(SHA256 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/minih264/minih264e.h" AVC_HASH)
if(NOT AVC_HASH STREQUAL "2e1741fd7eebd067d44410d089f7616f7283766fe79304d202a6ee94a4f7d365")
    message(FATAL_ERROR "Unexpected minih264e.h. See vendor/minih264/README.md")
endif()
add_library(cutleaf SHARED binding.cpp export.cpp minih264.c)
target_compile_features(cutleaf PRIVATE cxx_std_17)
target_compile_options(cutleaf PRIVATE -fexceptions -Wall -Wextra)
set_source_files_properties(minih264.c PROPERTIES COMPILE_OPTIONS "-O3;-fno-strict-aliasing")
target_link_libraries(cutleaf PRIVATE
    libace_napi.z.so libhilog_ndk.z.so
    libnative_media_core.so libnative_media_codecbase.so
    libnative_media_avsource.so libnative_media_avdemuxer.so libnative_media_avmuxer.so
    libnative_media_acodec.so libnative_media_vdec.so libnative_media_venc.so)
