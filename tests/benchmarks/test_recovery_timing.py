import pytest

from benchmarks.recovery_timing import TrialError, metrics, summarize


def sample(start, end, role):
    return {"start_s": start, "end_s": end, "role": role}


def test_measurement_uses_first_valid_backup_and_marks_polling_gap():
    observations = [sample(0, 0.1, "primary"), sample(3, 3.05, None), sample(3.3, 3.5, "backup"),
                    sample(3.6, 3.7, "backup"), sample(6.0, 6.05, "primary")]
    assert metrics(observations, 1, 2) == {
        "first_backup_s": 3.5,
        "from_fault_request_s": 2.5,
        "from_fault_ack_s": 1.5,
        "last_failed_request_start_s": 3,
        "backup_observation_gap_s": 0.5,
    }


def test_measurement_rejects_unobserved_outage_or_backup():
    with pytest.raises(TrialError, match="never observed the backup"):
        metrics([sample(1, 1.1, None)], 1, 1.5)
    with pytest.raises(TrialError, match="did not observe any unavailable response"):
        metrics([sample(0, 0.1, "primary"), sample(2, 2.1, "backup")], 1, 1.5)


def test_summary_keeps_failed_trials_in_the_denominator():
    rows = [
        {"event": "trial_result", "service": "voice", "batch_seconds": 2, "passed": True,
         "measurement": {"from_fault_request_s": value, "backup_observation_gap_s": 0.3}}
        for value in (6, 8)
    ]
    rows.append({"event": "trial_result", "service": "voice", "batch_seconds": 2, "passed": False,
                 "measurement": {"from_fault_request_s": 0, "backup_observation_gap_s": 5}})
    assert "| Voice | 2 s | 2 / 3 | 7.00 s (6.00 to 8.00 s) | n/a | 0.30 s |" in summarize(rows)


def test_summary_measures_observed_interruption_from_first_failed_sample():
    key = {"rep": 1, "service": "internet", "batch_seconds": 5}
    rows = [{**key, "event": "fault_request", "observed_s": 1},
            {**key, "event": "trial_result", "passed": True,
             "measurement": {"first_backup_s": 5, "from_fault_request_s": 4, "backup_observation_gap_s": 0.3},
             "client_samples": [sample(0, 0.1, None), sample(2, 2.1, None), sample(4.9, 5, "backup")]}]
    assert "| Internet | 5 s | 1 / 1 | 4.00 s (4.00 to 4.00 s) | 2.90 s | 0.30 s |" in summarize(rows)
