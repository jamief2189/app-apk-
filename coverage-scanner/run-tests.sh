#!/bin/sh
# Run the test classes side by side (Linux/macOS). Windows: Run-Offline-Tests.cmd
cd "$(dirname "$0")" || exit 1
pids=""
for t in PolicyTests $(sed -n '/^class RawTests/,/^class WireTests/s/.*def \(test_[a-z0-9_]*\).*/RawTests.\1/p' tests/test_survey.py) WireTests DecodeTests SurveyTests.test_whole_survey_and_report \
  SurveyTests.test_units_without_multi_reads_are_tried_one_at_a_time SurveyTests.test_bluetooth_drops_and_damaged_frames \
  SurveyTests.test_resume_does_not_repeat SurveyTests.test_nothing_atlas_has_is_asked_again SurveyTests.test_plan_counts SurveyTests.test_groups_from_the_first_car_test SurveyTests.test_guided_rule_on_real_patterns SurveyTests.test_firmware_is_optional SurveyTests.test_safety_stops \
  SurveyTests.test_silent_unit_is_reported_not_called_fault_free SurveyTests.test_decoded_values_are_separate_and_traceable; do
  ${PYTHON:-python3} -m unittest "tests.test_survey.$t" & pids="$pids $!"
done
code=0; for p in $pids; do wait "$p" || code=1; done; exit $code
