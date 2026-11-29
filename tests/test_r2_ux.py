"""R2 review fixes: no stale glob picks, failing cases shown, no tracebacks on bad inputs, several specs per
compile, one flag spelling, help on every command, located errors, stable receipts."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

from hsf.scaffold import init_workflow

REPO = Path(__file__).resolve().parents[1]


def _hsf(*argv: str, cwd: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONPATH=str(REPO))
    return subprocess.run([sys.executable, "-m", "hsf.cli", *argv], cwd=cwd, env=env, capture_output=True, text=True)


def _project(tmp_path: Path, name: str = "flow") -> Path:
    init_workflow(name, tmp_path)
    return tmp_path / "specs" / f"{name}.yaml"


def _edit_goldens(tmp_path: Path, edit, name: str = "flow") -> None:
    path = tmp_path / "goldens" / name / "cases.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    edit(rows)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def test_an_ambiguous_artifact_glob_is_refused(tmp_path):
    spec = _project(tmp_path)
    assert _hsf("compile", str(spec), cwd=tmp_path).returncode == 0
    data = yaml.safe_load(spec.read_text())
    data["steps"][1]["rules"][1]["if"] = "score >= 76.0"
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    assert _hsf("compile", str(spec), cwd=tmp_path).returncode == 0
    done = _hsf("goldens", "registry_store/flow-*.py", "flow", cwd=tmp_path)
    assert done.returncode == 2 and "matches 2 files" in done.stderr


def test_compile_prints_the_exact_next_command(tmp_path):
    spec = _project(tmp_path)
    done = _hsf("compile", str(spec), "--json", cwd=tmp_path)
    result = json.loads(done.stdout)
    assert result["next_argv"][:2] == ["hsf", "goldens"] and Path(result["next_argv"][2]).is_absolute()
    assert "next: hsf run " in _hsf("compile", str(spec), cwd=tmp_path).stdout


def test_a_golden_mismatch_names_the_case(tmp_path):
    spec = _project(tmp_path)
    _edit_goldens(tmp_path, lambda rows: rows[0]["expected"].update(status="DENIED"))
    done = _hsf("compile", str(spec), cwd=tmp_path)
    assert done.returncode == 2 and "gate accuracy failed" in done.stderr
    assert "case c00" in done.stderr and "cases.jsonl" in done.stderr


def test_a_golden_row_without_case_id_is_a_shape_error(tmp_path):
    spec = _project(tmp_path)
    _edit_goldens(tmp_path, lambda rows: rows[0].pop("case_id"))
    done = _hsf("compile", str(spec), cwd=tmp_path)
    assert done.returncode == 2 and "E_GOLDEN_SHAPE" in done.stderr and "Traceback" not in done.stderr


def test_validate_and_compile_agree_on_an_unknown_activity(tmp_path):
    spec = _project(tmp_path)
    data = yaml.safe_load(spec.read_text())
    data["steps"].append({"id": "notify", "type": "activity", "activity": "no_such_activity"})
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    for command in ("validate", "compile"):
        done = _hsf(command, str(spec), cwd=tmp_path)
        assert done.returncode == 2 and "E_UNKNOWN_ACTIVITY" in done.stderr and "Traceback" not in done.stderr


def test_challenge_reports_a_malformed_golden_row(tmp_path):
    spec = _project(tmp_path)
    path = tmp_path / "goldens" / "flow" / "cases.jsonl"
    path.write_text(path.read_text() + "not json\n")
    done = _hsf("challenge", str(spec), cwd=tmp_path)
    assert done.returncode == 2 and "E_GOLDEN_SHAPE" in done.stderr and "Traceback" not in done.stderr


def test_compile_takes_several_specs_and_can_run_the_challenge(tmp_path):
    first, second = _project(tmp_path, "flow"), _project(tmp_path, "other")
    done = _hsf("compile", str(first), str(second), "--challenge", cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout.count("COMPILED ") == 2 and done.stdout.count("CHALLENGE ") == 2
    assert (tmp_path / ".hsf" / "flow" / "challenge.json").is_file()


def test_challenge_accepts_out_and_feature(tmp_path):
    spec = _project(tmp_path)
    out = tmp_path / "proof" / "challenge.json"
    done = _hsf("challenge", str(spec), "--out", str(out), "--feature", "refund-portal", cwd=tmp_path)
    payload = json.loads(out.read_text())
    assert payload["feature"] == "refund-portal" and payload["workflow_spec"] == "flow", done.stderr


def test_missing_goldens_name_the_drafting_command(tmp_path):
    spec = _project(tmp_path)
    (tmp_path / "goldens" / "flow" / "cases.jsonl").unlink()
    assert "hsf goldens-draft" in _hsf("compile", str(spec), cwd=tmp_path).stderr


def test_every_top_level_command_has_help(tmp_path):
    out = _hsf("--help", cwd=tmp_path).stdout
    listed = out.split("{", 1)[1].split("}", 1)[0].split(",")
    described = [name for name in listed if f"    {name} " in out or f"    {name}\n" in out]
    missing = [name for name in listed if not any(line.strip().startswith(name + " ") and len(line.split()) > 1
                                                  for line in out.splitlines())]
    assert described and not missing, missing


def test_spec_errors_name_the_file_and_json_keeps_the_code(tmp_path):
    spec = _project(tmp_path)
    data = yaml.safe_load(spec.read_text())
    data["workflow_spec"] = "Bad-Name"
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    done = _hsf("validate", str(spec), cwd=tmp_path)
    assert done.stderr.startswith("hsf: E_SPEC_SCHEMA:") and str(spec) in done.stderr
    (tmp_path / "goldens" / "flow" / "cases.jsonl").write_text("not json\n")
    fixed = _project(tmp_path, "good")
    (tmp_path / "goldens" / "good" / "cases.jsonl").write_text("not json\n")
    result = json.loads(_hsf("compile", str(fixed), "--json", cwd=tmp_path).stdout)
    assert result["error"]["code"] == "E_GOLDEN_SHAPE"


def test_recompiling_unchanged_inputs_leaves_the_receipt_alone(tmp_path):
    spec = _project(tmp_path)
    first = json.loads(_hsf("compile", str(spec), "--json", cwd=tmp_path).stdout)
    receipt = tmp_path / first["receipt"]
    before = receipt.read_bytes()
    json.loads(_hsf("compile", str(spec), "--json", cwd=tmp_path).stdout)
    assert receipt.read_bytes() == before
    assert len(json.loads(before)["goldens_sha256"]) == 64
