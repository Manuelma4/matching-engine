# Fixtures are generated ITCH System Event frames. The mismatch has one extra
# payload byte. Each fixture ends with the two-byte zero-length marker.
function(check_census fixture from_stdin status row_bytes file_bytes identity wrong_length)
  set(path "${FIXTURES}/${fixture}.bin")
  if(from_stdin)
    execute_process(COMMAND "${CENSUS}" -
      INPUT_FILE "${path}" OUTPUT_VARIABLE report ERROR_VARIABLE diagnostic RESULT_VARIABLE result)
  else()
    execute_process(COMMAND "${CENSUS}" "${path}"
      OUTPUT_VARIABLE report ERROR_VARIABLE diagnostic RESULT_VARIABLE result)
  endif()
  string(REPLACE "\r\n" "\n" report "${report}")
  if(NOT result STREQUAL status)
    message(FATAL_ERROR "${fixture} (stdin=${from_stdin}) returned ${result}, expected ${status}\n${diagnostic}")
  endif()
  if(NOT report MATCHES "\nS[ ]+system event[ ]+1[ ]+${row_bytes}\r?\n")
    message(FATAL_ERROR "${fixture} (stdin=${from_stdin}) did not report ${row_bytes} frame bytes\n${report}")
  endif()
  if(NOT report MATCHES "end record = 16[ ]+${identity} file size\n")
    message(FATAL_ERROR "${fixture} (stdin=${from_stdin}) did not report the expected byte identity\n${report}")
  endif()
  foreach(expected IN ITEMS
      "file bytes   ${file_bytes}"
      "trailing     0 bytes outside complete frames"
      "anomalies    0 unknown type, ${wrong_length} wrong length")
    string(FIND "${report}" "${expected}\n" position)
    if(position EQUAL -1)
      message(FATAL_ERROR "${fixture} (stdin=${from_stdin}) missing: ${expected}\n${report}")
    endif()
  endforeach()
endfunction()

check_census(valid-frame FALSE 0 14 16 "==" 0)
check_census(length-mismatch FALSE 1 15 17 "!=" 1)
check_census(length-mismatch TRUE 1 15 17 "!=" 1)


if(UNIX)
  string(RANDOM LENGTH 12 id)
  set(report_path "${CMAKE_CURRENT_BINARY_DIR}/census-output-${id}.txt")
  execute_process(
    COMMAND sh -c "ulimit -f 0 && trap '' XFSZ && exec \"\$1\" \"\$2\""
      census "${CENSUS}" "${FIXTURES}/valid-frame.bin"
    OUTPUT_FILE "${report_path}" ERROR_VARIABLE diagnostic RESULT_VARIABLE result)
  file(REMOVE "${report_path}")
  if(NOT result STREQUAL "1" OR NOT diagnostic MATCHES "cannot finish census output")
    message(FATAL_ERROR "Census output failure returned ${result}\n${diagnostic}")
  endif()
endif()
