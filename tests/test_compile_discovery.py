from hashlib import sha256
import json
from pathlib import Path
import shutil

import pytest

from hsf.cli import main


REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def discovery(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spec = tmp_path / "specs" / "refund_review.yaml"
    spec.parent.mkdir()
    shutil.copyfile(REPO / "specs" / spec.name, spec)
    log = tmp_path / "observations.jsonl"
    digest = sha256(spec.read_bytes()).hexdigest()

    def write_log(*records):
        log.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")

    return spec, log, digest, write_log


def test_discovery_routes_distinct_decisions_through_review_and_compile(discovery, tmp_path, capsys):
    spec, log, digest, write_log = discovery
    rows = [dict(observation_id=f"event-{number}", spec_file_sha256=digest) for number in range(3)]
    stale = dict(observation_id="event-stale", spec_file_sha256="0" * 64)
    discover = ["discover", str(spec), str(log)]
    write_log(rows[0], rows[0], rows[1], stale)
    main(discover)
    below = json.loads(capsys.readouterr().out)
    assert below["status"] == "below_threshold"
    assert below["distinct_observations"] == 2
    assert "compile_after_review_argv" not in below

    write_log(*rows, stale)
    main(discover)
    candidate = json.loads(capsys.readouterr().out)
    assert candidate["status"] == "review_required"
    assert candidate["observations_sha256"] == sha256(log.read_bytes()).hexdigest()
    assert candidate["spec_file_sha256"] == digest
    assert candidate["distinct_observations"] == 3
    assert sorted(path.name for path in tmp_path.iterdir()) == ["observations.jsonl", "specs"]

    main(candidate["draft_argv"][1:])
    capsys.readouterr()
    golden_dir = tmp_path / "goldens" / spec.stem
    draft = (golden_dir / "cases.draft.jsonl").read_text(encoding="utf-8")
    assert all(json.loads(line)["expected"] is None for line in draft.splitlines())
    compile_argv = candidate["compile_after_review_argv"][1:]
    with pytest.raises(SystemExit, match="2"):
        main(compile_argv)
    assert json.loads(capsys.readouterr().out)["shipped"] is False
    assert not (tmp_path / "registry_store").exists()

    shutil.copyfile(REPO / "goldens" / spec.stem / "cases.jsonl", golden_dir / "cases.jsonl")
    main(compile_argv)
    compiled = json.loads(capsys.readouterr().out)
    assert compiled["shipped"] is True
    assert Path(compiled["artifact"]).is_file()

    with spec.open("ab") as stream:
        stream.write(b"\n# spec amended after review\n")
    with pytest.raises(SystemExit, match="2"):
        main(compile_argv)
    assert json.loads(capsys.readouterr().out)["shipped"] is False


def test_discovery_rejects_conflicting_observations(discovery, capsys):
    spec, log, digest, write_log = discovery
    write_log(dict(observation_id="same", spec_file_sha256=digest),
              dict(observation_id="same", spec_file_sha256="0" * 64))
    with pytest.raises(SystemExit, match="2"):
        main(["discover", str(spec), str(log)])
    result = capsys.readouterr()
    assert "reuses an ID" in result.err
    assert "same" not in result.err
    assert not result.out


def test_discovery_bounds_input_and_omits_rejected_payload(discovery, capsys):
    spec, log, digest, write_log = discovery
    discover = ["discover", str(spec), str(log)]
    write_log(dict(observation_id="valid", spec_file_sha256=digest, text="private payload"))
    with pytest.raises(SystemExit, match="2"):
        main(discover)
    assert "private payload" not in capsys.readouterr().err

    log.write_bytes(b" " * 1_048_577)
    with pytest.raises(SystemExit, match="2"):
        main(discover)
    assert "exceed 1 MiB" in capsys.readouterr().err

    with pytest.raises(SystemExit, match="2"):
        main([*discover, "--min-observations", "1"])
    assert "must be at least 2" in capsys.readouterr().err
