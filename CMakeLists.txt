cmake_minimum_required(VERSION 3.21)
project(matching_engine LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

if(PROJECT_IS_TOP_LEVEL)
  set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
  if(NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
  endif()
endif()

option(ME_SANITIZE "Build with AddressSanitizer + UndefinedBehaviorSanitizer" OFF)
option(ME_BUILD_BENCH "Build the benchmark" ${PROJECT_IS_TOP_LEVEL})
option(ME_BUILD_TESTS "Build the public engine regression checks" OFF)
option(ME_BUILD_FEED_HANDLER "Build the offline feed-handler component" OFF)

add_library(me_warnings INTERFACE)
target_compile_options(me_warnings INTERFACE -Wall -Wextra -Wpedantic -Wshadow -Wconversion)

if(ME_SANITIZE)
  add_compile_options(-fsanitize=address,undefined -fno-omit-frame-pointer)
  add_link_options(-fsanitize=address,undefined)
endif()

add_library(me src/book_v1.cpp src/book.cpp)
target_include_directories(me PUBLIC include)
target_link_libraries(me PRIVATE me_warnings)

# Deterministic order-flow regimes, shared with projects that replay them.
add_library(me_workloads bench/workloads.cpp)
target_include_directories(me_workloads PUBLIC bench)
target_link_libraries(me_workloads PUBLIC me PRIVATE me_warnings)

if(ME_BUILD_BENCH)
  add_executable(me_bench bench/main.cpp)
  target_link_libraries(me_bench PRIVATE me_workloads me_warnings)
endif()

# Refresh CTest registration when an existing build turns the checks off.
enable_testing()
if(ME_BUILD_TESTS)
  add_executable(me_check_level_volume tests/level_volume.cpp)
  target_link_libraries(me_check_level_volume PRIVATE me me_warnings)
  add_test(NAME me_level_volume COMMAND me_check_level_volume)

  add_executable(me_check_workload tests/workload_fingerprint.cpp)
  target_link_libraries(me_check_workload PRIVATE me_workloads me_warnings)
  add_test(NAME me_workload_fingerprint COMMAND me_check_workload)
endif()

# Reuse this checkout's shared primitives and workloads in the feed replica.
if(ME_BUILD_FEED_HANDLER)
  add_subdirectory(feed-handler)
  if(ME_BUILD_TESTS)
    add_test(NAME me_itch_loopback COMMAND itch_loopback --ops 200 --seed 42)
    add_test(NAME me_itch_loopback_invalid_count COMMAND itch_loopback --ops 2junk)
    add_test(NAME me_itch_loopback_missing_output COMMAND itch_loopback --ops 0 --out --seed)
    set_tests_properties(me_itch_loopback_invalid_count me_itch_loopback_missing_output PROPERTIES WILL_FAIL TRUE)
    if(UNIX)
      add_test(NAME me_itch_replay_write_error
        COMMAND ${CMAKE_COMMAND}
          "-DREPLAY=$<TARGET_FILE:itch_replay>"
          "-DFEED=${CMAKE_CURRENT_SOURCE_DIR}/tests/fixtures/itch-census/valid-frame.bin"
          -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/check_itch_replay_output.cmake")
      add_test(NAME me_itch_loopback_write_error
        COMMAND ${CMAKE_COMMAND}
          "-DLOOPBACK=$<TARGET_FILE:itch_loopback>"
          -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/check_itch_loopback_write.cmake")
    endif()
    add_test(NAME me_itch_census_counts
      COMMAND ${CMAKE_COMMAND}
        "-DCENSUS=$<TARGET_FILE:itch_census>"
        "-DFIXTURES=${CMAKE_CURRENT_SOURCE_DIR}/tests/fixtures/itch-census"
        -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/check_itch_census.cmake")
    add_test(NAME me_itch_report_output_paths
      COMMAND ${CMAKE_COMMAND}
        "-DJOURNAL=$<TARGET_FILE:itch_journal_replay>"
        "-DSNAPSHOTS=$<TARGET_FILE:itch_snapshots>"
        "-DFEED=${CMAKE_CURRENT_SOURCE_DIR}/tests/fixtures/itch-census/valid-frame.bin"
        -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/check_itch_report_output_paths.cmake")
  endif()
endif()
