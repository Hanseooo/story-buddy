"""run_timing_report: stage and call timing read from exports, no database or network."""

from scripts.run_timing_report import main

CHECKPOINT_HEADER = "thread_id,step,source,ts,updated_channels\n"
JOBS_HEADER = (
    "id,created_at,worker_finished_at,status,moderation_mode,"
    "image_count,regen_count,scenes_total\n"
)


def _write(tmp_path, checkpoints: str, jobs: str):
    c = tmp_path / "checkpoints.csv"
    j = tmp_path / "jobs.csv"
    c.write_text(CHECKPOINT_HEADER + checkpoints, encoding="utf-8")
    j.write_text(JOBS_HEADER + jobs, encoding="utf-8")
    return str(c), str(j)


def test_stages_reports_machine_time_and_keeps_reveal_as_human_wait(tmp_path, capsys):
    checkpoints, jobs = _write(
        tmp_path,
        'job-1,0,input,2026-12-01T10:00:00+00:00,"[""branch:to:analyze""]"\n'
        'job-1,1,loop,2026-12-01T10:00:30+00:00,"[""branch:to:reveal""]"\n'
        'job-1,2,loop,2026-12-01T10:00:40+00:00,"[""branch:to:generate_scene""]"\n'
        'job-1,3,loop,2026-12-01T10:05:40+00:00,"[]"\n',
        "job-1,2026-12-01T10:00:00+00:00,2026-12-01T10:05:40+00:00,done,baseline,4,0,4\n",
    )

    assert main(["stages", checkpoints, jobs]) == 0
    out = capsys.readouterr().out

    assert "runs: 1" in out
    assert "| analyze | 1 | 30.0 | 30.0 |" in out
    assert "| generate_scene | 1 | 300.0 | 300.0 |" in out
    human = out.split("Human wait")[1]
    assert "| reveal | 1 | 10.0 | 10.0 |" in human
    assert "| reveal |" not in out.split("Human wait")[0]


def test_stages_says_inconclusive_when_no_checkpoint_names_its_stage(tmp_path, capsys):
    checkpoints, jobs = _write(
        tmp_path,
        "job-1,0,input,2026-12-01T10:00:00+00:00,[]\n"
        "job-1,1,loop,2026-12-01T10:00:30+00:00,\n"
        "job-1,2,loop,2026-12-01T10:05:40+00:00,[]\n",
        "job-1,2026-12-01T10:00:00+00:00,2026-12-01T10:05:40+00:00,done,baseline,4,0,4\n",
    )

    assert main(["stages", checkpoints, jobs]) == 0
    out = capsys.readouterr().out

    assert "inconclusive" in out
    assert "| analyze |" not in out


def _call(job, kind, seconds, outcome="completed"):
    return (
        f"INFO:providers:provider_call job_id={job} kind={kind} model=m seconds={seconds:.3f} "
        f"outcome={outcome} retries=0 fal_queue_s= fal_inference_s=\n"
    )


def test_calls_summarises_each_kind_and_each_job_and_ignores_other_lines(tmp_path, capsys):
    log = tmp_path / "worker.log"
    log.write_text(
        _call("job-1", "judge", 2)
        + "INFO:pipeline.consistency_check:scene 1 verdict pass\n"
        + _call("job-1", "judge", 4, "failed")
        + _call("job-1", "image_edit", 30)
        + _call("job-2", "image_draw", 99),
        encoding="utf-8",
    )

    assert main(["calls", str(log), "--jobs", "job-1"]) == 0
    out = capsys.readouterr().out

    assert "| judge | 2 | 3.0 | 6.0 | 1 | 0 |" in out
    assert "| image_edit | 1 | 30.0 | 30.0 | 0 | 0 |" in out
    assert "| job-1 | 1 | 1 |" in out
    assert "image_draw" not in out
    assert "job-2" not in out
