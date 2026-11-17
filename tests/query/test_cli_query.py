"""`agent-context search` / `get` end to end: the real writer builds the index (indexed_project),
the CLI is called in-process through main(). Lives under tests/query/ so the indexed_project
fixture is visible. Everything is under tmp_path."""
from __future__ import annotations

import json
import shutil
import threading
from pathlib import Path

import pytest

from agent_context.cli import main
from tests.query.conftest import SHIPPED_CONFIG, IndexedProject


@pytest.fixture
def cli_args(indexed_project: IndexedProject) -> list[str]:
    # The ranker config is read from the repo config dir, which the fixture does not populate.
    shutil.copy(SHIPPED_CONFIG / "ranker.yaml", indexed_project.config_dir / "ranker.yaml")
    return ["--config-dir", str(indexed_project.config_dir), "--local-config", str(indexed_project.local_config)]


def _run(capsys, argv: list[str]) -> tuple[int, str, str]:
    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _freshness_ok(line: str) -> bool:
    return line.startswith("state=") and " generation=" in line and " stale=" in line


def _keys(payload: dict) -> set[str]:
    return {f"{r['source_root_id']}/{r['relative_path']}" for r in payload["results"]}


def test_search_json_round_trip(indexed_project, cli_args, capsys):
    code, out, _ = _run(capsys, ["search", "Always prefer small reviewable commits", "--json", *cli_args])
    assert code == 0
    assert len(out.strip().splitlines()) == 1
    payload = json.loads(out)
    assert "approved-memory/global-style.md" in _keys(payload)
    first = payload["results"][0]
    assert "canonical_path" not in first
    assert first["start_line"] >= 1 and first["snippet"]
    assert payload["freshness"]["index_generation"] >= 1
    assert payload["scope"] == "default"
    assert out.strip() == json.dumps(payload, sort_keys=True, ensure_ascii=False)


def test_search_json_show_paths_includes_canonical_path(indexed_project, cli_args, capsys):
    _, out, _ = _run(capsys, ["search", "Always prefer small reviewable commits", "--json", "--show-paths", *cli_args])
    first = json.loads(out)["results"][0]
    assert first["canonical_path"].endswith("global-style.md")


def test_search_plain_text_format(indexed_project, cli_args, capsys):
    code, out, _ = _run(capsys, ["search", "Always prefer small reviewable commits", *cli_args])
    assert code == 0
    lines = out.splitlines()
    assert "approved-memory/global-style.md  [approved/" in lines[0]
    assert lines[1].startswith("  ")
    assert lines[-1].startswith("state=") and " generation=" in lines[-1] and " stale=" in lines[-1]


@pytest.mark.parametrize("command", [["search", "rollout"], ["get", "approved-memory", "global-style.md"]])
def test_cwd_and_project_together_exit_2(indexed_project, cli_args, capsys, command):
    alpha = str(indexed_project.repo_dirs["alpha"])
    assert main([*command, "--cwd", alpha, *cli_args]) == 0  # each alone is fine
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        main([*command, "--cwd", alpha, "--project", "x", *cli_args])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert "not allowed with" in captured.err
    assert captured.out == ""


def test_search_defaults_to_process_cwd(monkeypatch, indexed_project, cli_args, capsys):
    monkeypatch.chdir(indexed_project.repo_dirs["alpha"])
    code, out, _ = _run(capsys, ["search", "blue green rollout", "--json", *cli_args])
    assert code == 0
    keys = _keys(json.loads(out))
    assert any(k.endswith("/alpha-hint.md") for k in keys)
    assert not any(k.endswith("/beta-hint.md") for k in keys)


def test_search_with_project_does_not_add_process_cwd(monkeypatch, indexed_project, cli_args, capsys):
    monkeypatch.chdir(indexed_project.repo_dirs["alpha"])
    code, out, _ = _run(
        capsys, ["search", "blue green rollout", "--json", "--project", indexed_project.project_ids["beta"], *cli_args]
    )
    assert code == 0
    payload = json.loads(out)
    keys = _keys(payload)
    assert any(k.endswith("/beta-hint.md") for k in keys)
    assert not any(k.endswith("/alpha-hint.md") for k in keys)
    assert payload["project_context"]["source"] == "project"


def test_search_without_show_paths_has_no_absolute_path(tmp_path, indexed_project, cli_args, capsys):
    alpha_dir = str(indexed_project.repo_dirs["alpha"])
    for argv in (
        ["search", "blue green rollout", "--cwd", alpha_dir, *cli_args],
        ["search", "blue green rollout", "--cwd", alpha_dir, "--json", *cli_args],
        ["get", "approved-memory", "global-style.md", *cli_args],
        ["get", "approved-memory", "global-style.md", "--json", *cli_args],
    ):
        code, out, err = _run(capsys, argv)
        assert code == 0
        assert str(tmp_path) not in out + err
    _, out, _ = _run(capsys, ["search", "blue green rollout", "--cwd", alpha_dir, "--show-paths", *cli_args])
    assert str(tmp_path) in out


def test_search_limit_over_max_is_invalid_arguments(indexed_project, cli_args, capsys):
    code, out, err = _run(capsys, ["search", "rollout", "--limit", "21", *cli_args])
    assert code == 1
    assert err.startswith("agent-context: invalid_arguments: ")
    code, out, _ = _run(capsys, ["search", "rollout", "--limit", "21", "--json", *cli_args])
    assert code == 1
    assert json.loads(out)["error"]["code"] == "invalid_arguments"


def test_get_returns_segments_with_content_caveat(indexed_project, cli_args, capsys):
    code, out, _ = _run(capsys, ["get", "approved-memory", "global-style.md", *cli_args])
    assert code == 0
    assert "--- lines " in out
    assert "(segment " in out
    assert _freshness_ok(out.splitlines()[-1])
    assert "small reviewable commits" in out
    assert "source file" in out  # the indexed-content caveat points at the original file
    code, out, _ = _run(capsys, ["get", "approved-memory", "global-style.md", "--json", *cli_args])
    payload = json.loads(out)
    assert payload["segments"] and payload["truncated"] is False
    assert "canonical_path" not in payload["document"]


def test_get_truncated_marker(indexed_project, cli_args, capsys):
    code, out, _ = _run(capsys, ["get", "approved-memory", "global-style.md", "--max-chars", "5", *cli_args])
    assert code == 0
    lines = out.splitlines()
    assert lines[-2] == "--- truncated ---"
    assert _freshness_ok(lines[-1])
    _, full, _ = _run(capsys, ["get", "approved-memory", "global-style.md", "--json", *cli_args])
    _, cut, _ = _run(capsys, ["get", "approved-memory", "global-style.md", "--max-chars", "5", "--json", *cli_args])
    full_chars = sum(len(g["text"]) for g in json.loads(full)["segments"])
    cut_payload = json.loads(cut)
    assert full_chars > 5
    assert cut_payload["truncated"] is True
    assert sum(len(g["text"]) for g in cut_payload["segments"]) == 5


def test_get_hidden_document_exit_1_with_not_found(indexed_project, cli_args, capsys):
    code, out, err = _run(capsys, ["get", "approved-memory", "excluded-note.md", *cli_args])
    assert code == 1
    assert out == ""
    assert err.startswith("agent-context: not_found: ")
    code, out, _ = _run(capsys, ["get", "approved-memory", "excluded-note.md", "--json", *cli_args])
    assert code == 1
    assert json.loads(out)["error"]["code"] == "not_found"


def test_get_lines_option(indexed_project, cli_args, capsys):
    code, out, _ = _run(capsys, ["get", "approved-memory", "global-style.md", "--lines", "1:1000", "--json", *cli_args])
    assert code == 0
    assert json.loads(out)["requested_range"] == [1, 1000]


def test_search_on_missing_index_exit_1_index_unavailable(indexed_project, cli_args, capsys):
    indexed_project.db_path.unlink()
    code, out, err = _run(capsys, ["search", "rollout", *cli_args])
    assert code == 1
    assert err.startswith("agent-context: index_unavailable: ")
    code, out, _ = _run(capsys, ["search", "rollout", "--json", *cli_args])
    assert code == 1
    assert json.loads(out)["error"]["code"] == "index_unavailable"


def test_search_bad_config_exit_2(tmp_path, capsys):
    code, _, err = _run(capsys, ["search", "x", "--config-dir", str(tmp_path / "nope"), "--local-config", str(tmp_path / "nope.yaml")])
    assert code == 2
    assert err.startswith("agent-context: ")


def test_search_is_read_only(indexed_project, cli_args, capsys, dir_snapshot):
    state = indexed_project.db_path.parent

    def snapshot():
        # SQLite itself touches the WAL index (-shm) when any reader attaches; everything else must be unchanged.
        return {k: v for k, v in dir_snapshot(state).items() if not k.endswith("-shm")}

    before = snapshot()
    _run(capsys, ["search", "rollout", *cli_args])
    _run(capsys, ["get", "approved-memory", "global-style.md", *cli_args])
    assert snapshot() == before


def test_concurrent_writer_snapshot_via_cli(indexed_project, cli_args, capsys):
    """Spec 8.2 first concurrency item: every CLI search sees one consistent snapshot, so the
    generation it reports matches exactly the documents it returns. The writer pauses after
    MIDWAY commits until a search has run, so a mid-flight state is observed by construction."""
    total, midway = 8, 4
    names = [f"burst-{i}.md" for i in range(total)]
    generation_of: dict[str, int] = {}
    reached_midway, proceed = threading.Event(), threading.Event()
    finished = threading.Event()
    failures: list[BaseException] = []

    def current_generation() -> int:
        from agent_context.store import schema  # noqa: PLC0415

        conn = schema.open_reader(indexed_project.db_path)
        try:
            return int(schema.read_meta(conn)["index_generation"])
        finally:
            conn.close()

    def writer() -> None:
        try:
            for i, name in enumerate(names):
                indexed_project.add_global_doc(name, "burstmarker unique concurrent text.\n")
                generation_of[f"approved-memory/{name}"] = current_generation()  # sole writer: exact
                if i + 1 == midway:
                    reached_midway.set()
                    assert proceed.wait(60), "no search ran at the midway point"
        except BaseException as exc:  # noqa: BLE001 - surfaced in the main thread
            failures.append(exc)
            reached_midway.set()
        finally:
            finished.set()

    thread = threading.Thread(target=writer)
    thread.start()
    outputs: list[dict] = []
    while not finished.is_set() or len(outputs) < 3:
        at_midway = reached_midway.is_set() and not proceed.is_set()
        code, out, _ = _run(capsys, ["search", "burstmarker", "--limit", "20", "--json", *cli_args])
        assert code == 0
        outputs.append(json.loads(out))
        if at_midway:
            proceed.set()
    thread.join()
    assert not failures, failures
    assert len(generation_of) == total

    # Evaluated after the run, with every commit's generation known.
    seen_sizes = []
    for payload in outputs:
        reported = payload["freshness"]["index_generation"]
        seen = {k for k in _keys(payload) if "/burst-" in k}
        expected = {k for k, g in generation_of.items() if g <= reported}
        assert seen == expected, (reported, seen, generation_of)
        seen_sizes.append(len(seen))
    assert any(0 < n < total for n in seen_sizes), seen_sizes
