string(RANDOM LENGTH 12 run_id)
set(output "${CMAKE_CURRENT_BINARY_DIR}/itch-loopback-write-${run_id}.bin")
execute_process(COMMAND "${LOOPBACK}" --ops 0 --out "${output}"
  RESULT_VARIABLE status OUTPUT_VARIABLE report ERROR_VARIABLE diagnostic)
if(NOT status STREQUAL "0" OR NOT report MATCHES "written " OR NOT EXISTS "${output}")
  message(FATAL_ERROR "Loopback control could not write a feed: ${status}\n${report}\n${diagnostic}")
endif()
file(SIZE "${output}" bytes)
file(REMOVE "${output}")
if(bytes EQUAL 0)
  message(FATAL_ERROR "Loopback control produced an empty feed")
endif()

# Force excess writes to return an error so buffered stdio can report it at close.
execute_process(
  COMMAND sh -c "ulimit -f 0 && trap '' XFSZ && exec \"\$1\" --ops 0 --out \"\$2\"" checkout "${LOOPBACK}" "${output}"
  RESULT_VARIABLE status OUTPUT_VARIABLE report ERROR_VARIABLE diagnostic)
file(REMOVE "${output}")
if(NOT status STREQUAL "1" OR NOT diagnostic MATCHES "cannot (write|finish)" OR report MATCHES "written ")
  message(FATAL_ERROR "Loopback write failure returned ${status}\n${report}\n${diagnostic}")
endif()
