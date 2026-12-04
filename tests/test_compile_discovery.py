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


def test_reviewed_recurrence_compiles_with_pinned_inputs_and_standard_gates(discovery, tmp_path, capsys):
    spec, log, digest, write_log = discovery
    rows = [dict(observation_id=f"event-{number}", spec_file_sha256=digest) for number in range(3)]
    original = (REPO / "goldens" / spec.stem / "cases.jsonl").read_bytes()
    golden_path = tmp_path / "goldens" / spec.stem / "cases.jsonl"
    registry = tmp_path / "registry_store"
    receipts = tmp_path / "receipts"
    discover = ["discover", str(spec), str(log), "--compile-reviewed"]
    spec_pin = [*discover, "--expected-spec-file-sha256", digest]

    def pinned(goldens):
        return [*spec_pin, "--expected-goldens-sha256", sha256(goldens).hexdigest()]

    def rejected(argv, message):
        with pytest.raises(SystemExit, match="2"):
            main(argv)
        observed = capsys.readouterr()
        assert message in observed.err
        assert not observed.out
        assert not registry.exists()
        assert not receipts.exists()

    write_log(*rows[:2])
    main(pinned(original))
    assert json.loads(capsys.readouterr().out)["status"] == "below_threshold"
    assert not golden_path.parent.exists()
    assert not registry.exists()
    assert not receipts.exists()

    write_log(*rows)
    rejected(spec_pin, "requires both reviewed SHA-256 pins")
    rejected(pinned(original), "goldens not found")
    golden_path.parent.mkdir(parents=True)
    golden_path.write_bytes(original + b"\n")
    rejected(pinned(original), "E_GOLDENS_DRIFT")

    draft = b'{"case_id":"draft","input_text":"sample","extracted":{},"expected":null}\n'
    golden_path.write_bytes(draft)
    rejected(pinned(draft), "E_GOLDEN_SHAPE")

    invalid = [json.loads(line) for line in original.splitlines() if line.strip()]
    invalid[0]["expected"]["reason"] = "does-not-match"
    mismatched = "\n".join(map(json.dumps, invalid)).encode()
    golden_path.write_bytes(mismatched)
    rejected(pinned(mismatched), "artifact failed gates")

    golden_path.write_bytes(original)
    main(pinned(original))
    decision = json.loads(capsys.readouterr().out)
    assert decision["status"] == "compiled"
    assert decision["compile"]["shipped"] is True
    assert Path(decision["compile"]["artifact"]).is_file()
    receipt = json.loads(Path(decision["compile"]["receipt"]).read_text(encoding="utf-8"))
    assert receipt["spec_file_sha256"] == digest
    assert receipt["goldens_sha256"] == sha256(original).hexdigest()
    assert receipt["discovery"] == {
        "observations_sha256": sha256(log.read_bytes()).hexdigest(),
        "distinct_observations": 3,
        "min_observations": 3,
    }
    assert [gate["gate"] for gate in receipt["gates"]] == ["security", "syntax", "execution", "accuracy"]
    assert all(gate["passed"] for gate in receipt["gates"])

    spec.write_bytes(spec.read_bytes() + b"\n# changed after review\n")
    with pytest.raises(SystemExit, match="2"):
        main(pinned(original))
    assert "E_SPEC_DRIFT" in capsys.readouterr().err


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
