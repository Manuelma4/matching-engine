string(RANDOM LENGTH 12 run_id)
set(scratch "${CMAKE_CURRENT_BINARY_DIR}/itch-report-output-${run_id}")
file(MAKE_DIRECTORY "${scratch}")

function(check_missing_path option)
  execute_process(COMMAND ${ARGN}
    WORKING_DIRECTORY "${scratch}" RESULT_VARIABLE status
    OUTPUT_VARIABLE report ERROR_VARIABLE diagnostic)
  file(GLOB outputs "${scratch}/*")
  string(FIND "${diagnostic}" "${option}: expected a file path" found)
  if(NOT status STREQUAL "2" OR found EQUAL -1 OR report OR outputs)
    message(FATAL_ERROR "${option} returned ${status} and created [${outputs}]\n${report}\n${diagnostic}")
  endif()
endfunction()

check_missing_path(--checkpoints "${JOURNAL}"
  --raw --max-orders 16 --checkpoints --allow-partial "${FEED}")
check_missing_path(--out "${SNAPSHOTS}"
  --symbol TEST --max-orders 16 --out --strict --summary summary.json "${FEED}")
check_missing_path(--summary "${SNAPSHOTS}"
  --symbol TEST --max-orders 16 --output snapshot.csv --summary --strict "${FEED}")

execute_process(COMMAND "${SNAPSHOTS}"
  --symbol TEST --max-orders 16 --out duplicate.csv --summary ./duplicate.csv "${FEED}"
  WORKING_DIRECTORY "${scratch}" RESULT_VARIABLE status
  OUTPUT_VARIABLE report ERROR_VARIABLE diagnostic)
file(GLOB outputs "${scratch}/*")
string(FIND "${diagnostic}" "two distinct output paths" found)
if(NOT status STREQUAL "2" OR found EQUAL -1 OR report OR outputs)
  message(FATAL_ERROR "Aliased snapshot outputs returned ${status} and created [${outputs}]\n${report}\n${diagnostic}")
endif()

execute_process(COMMAND "${JOURNAL}"
  --raw --max-orders 16 --checkpoints ./--day.csv "${FEED}"
  WORKING_DIRECTORY "${scratch}" RESULT_VARIABLE status
  OUTPUT_VARIABLE report ERROR_VARIABLE diagnostic)
if(NOT status STREQUAL "0" OR NOT EXISTS "${scratch}/--day.csv")
  message(FATAL_ERROR "Explicit relative output returned ${status}\n${report}\n${diagnostic}")
endif()
file(REMOVE_RECURSE "${scratch}")
