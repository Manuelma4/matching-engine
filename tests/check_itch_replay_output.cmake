execute_process(
  COMMAND "${REPLAY}" --allow-partial --top 0 --max-orders 8 "${FEED}"
  OUTPUT_VARIABLE report ERROR_VARIABLE diagnostic RESULT_VARIABLE result)
if(NOT result STREQUAL "0" OR NOT report MATCHES "validation +passed")
  message(FATAL_ERROR "Replay fixture returned ${result}\n${report}\n${diagnostic}")
endif()

string(RANDOM LENGTH 12 id)
set(report_path "${CMAKE_CURRENT_BINARY_DIR}/replay-output-${id}.txt")
execute_process(
  COMMAND sh -c "ulimit -f 0 && trap '' XFSZ && exec \"\$1\" --allow-partial --top 0 --max-orders 8 \"\$2\""
    replay "${REPLAY}" "${FEED}"
  OUTPUT_FILE "${report_path}" ERROR_VARIABLE diagnostic RESULT_VARIABLE result)
file(REMOVE "${report_path}")
if(NOT result STREQUAL "1" OR NOT diagnostic MATCHES "cannot finish replay output")
  message(FATAL_ERROR "Replay output failure returned ${result}\n${diagnostic}")
endif()
