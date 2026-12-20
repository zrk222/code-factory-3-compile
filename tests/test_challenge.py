import json
from pathlib import Path

from hsf.challenge import challenge_spec


ROOT = Path(__file__).resolve().parents[1]


def test_decision_counterfactual_kills_every_rule_and_injection_override():
    payload = challenge_spec(
        ROOT / "specs" / "glp1_review.yaml",
        ROOT / "goldens" / "glp1_review" / "cases.jsonl",
    )
    assert payload["schema"] == "factory.challenge.v1"
    assert payload["passed"] is True
    assert payload["mutants_total"] > 1
    assert payload["mutants_killed"] == payload["mutants_total"]
    assert any(item["unit"] == "injection_override" for item in payload["mutations"])


def test_cli_challenge_writes_receipt(tmp_path):
    from hsf.cli import main
    out = tmp_path / "challenge.json"
    main(["challenge", str(ROOT / "specs" / "glp1_review.yaml"), "-o", str(out)])
    payload = json.loads(out.read_text())
    assert payload["brick"] == "hsf"
    assert payload["passed"] is True


def _project(tmp_path, cases_text=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "specs").mkdir()
    spec = tmp_path / "specs" / "glp1_review.yaml"
    spec.write_text((ROOT / "specs" / "glp1_review.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    goldens = tmp_path / "goldens" / "glp1_review"
    goldens.mkdir(parents=True)
    text = (ROOT / "goldens" / "glp1_review" / "cases.jsonl").read_text(encoding="utf-8")
    (goldens / "cases.jsonl").write_text(text if cases_text is None else cases_text, encoding="utf-8")
    return spec, goldens / "cases.jsonl"


def test_challenge_fails_when_goldens_are_empty(tmp_path):
    spec, goldens = _project(tmp_path, cases_text="")
    payload = challenge_spec(spec, goldens)
    assert payload["passed"] is False
    assert payload["baseline"] == {"passed": False, "cases": 0}


def test_challenge_fails_when_unmutated_source_already_fails_goldens(tmp_path):
    rows = [json.loads(line) for line in (ROOT / "goldens" / "glp1_review" / "cases.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    for row in rows:
        row["expected"]["status"] = "WRONG"
    spec, goldens = _project(tmp_path, cases_text="\n".join(json.dumps(row) for row in rows) + "\n")
    payload = challenge_spec(spec, goldens)
    assert payload["passed"] is False
    assert payload["baseline"] == {"passed": False, "cases": len(rows)}


def test_challenge_default_goldens_resolve_from_the_spec_project_not_cwd(tmp_path, monkeypatch):
    spec, goldens = _project(tmp_path / "project")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    payload = challenge_spec(spec)
    assert payload["passed"] is True
    assert payload["baseline"]["passed"] is True
    assert Path(payload["goldens_path"]).resolve() == goldens.resolve()


def test_cli_challenge_receipt_is_written_atomically(tmp_path, monkeypatch):
    import os
    from hsf import cli
    replaced = []
    real_replace = os.replace

    def spy(src, dst):
        replaced.append(Path(dst))
        return real_replace(src, dst)

    monkeypatch.setattr(cli.os, "replace", spy)
    out = tmp_path / "challenge.json"
    cli.main(["challenge", str(ROOT / "specs" / "glp1_review.yaml"), "-o", str(out)])
    assert replaced == [out]
    assert json.loads(out.read_text(encoding="utf-8"))["passed"] is True
    assert sorted(path.name for path in tmp_path.iterdir()) == ["challenge.json"]
