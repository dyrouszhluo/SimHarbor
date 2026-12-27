cmake_minimum_required(VERSION 3.15)
project(cutleaf LANGUAGES C CXX)
find_program(AVC_NODE node HINTS "$ENV{DEVECO_NODE_HOME}/bin" "$ENV{NODE_HOME}/bin")
if(NOT AVC_NODE)
    message(FATAL_ERROR "Node.js from the HarmonyOS toolchain is required for prepare-avc.mjs")
endif()
set(AVC_HEADER "${CMAKE_CURRENT_BINARY_DIR}/minih264e-patched.h")
add_custom_command(OUTPUT "${AVC_HEADER}"
    COMMAND "${AVC_NODE}" "${CMAKE_CURRENT_SOURCE_DIR}/prepare-avc.mjs" "${AVC_HEADER}"
    DEPENDS prepare-avc.mjs vendor/minih264/minih264e.h
    VERBATIM)
add_library(cutleaf SHARED binding.cpp export.cpp minih264.c "${AVC_HEADER}")
target_include_directories(cutleaf PRIVATE "${CMAKE_CURRENT_BINARY_DIR}")
target_compile_features(cutleaf PRIVATE cxx_std_17)
target_compile_options(cutleaf PRIVATE -fexceptions -Wall -Wextra)
# The pixel loops also run on software-only emulators during debug exports.
set_source_files_properties(binding.cpp export.cpp PROPERTIES COMPILE_OPTIONS "-O3")
set_source_files_properties(minih264.c PROPERTIES COMPILE_OPTIONS "-O3;-fno-strict-aliasing")
target_link_libraries(cutleaf PRIVATE
    libace_napi.z.so libhilog_ndk.z.so
    libnative_media_core.so libnative_media_codecbase.so
    libnative_media_avsource.so libnative_media_avdemuxer.so libnative_media_avmuxer.so
    libnative_media_acodec.so libnative_media_vdec.so libnative_media_venc.so)
