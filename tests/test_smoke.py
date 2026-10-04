import tomllib
from pathlib import Path

from agent_context.cli import main


def test_main_with_no_args_returns_zero():
    assert main([]) == 0


def test_package_is_importable():
    import agent_context

    assert agent_context.__name__ == "agent_context"


def test_requires_python_is_at_least_3_13():
    # M6: Path.resolve(strict=True) raises RuntimeError (not OSError) on a symlink loop
    # before Python 3.13; safe_walk()/build_slug_index()/read_snapshot()/run_inventory()
    # only ever catch OSError at those boundaries, and the suite has only run on 3.14. A
    # looped configured root would crash the whole inventory uncaught on 3.11/3.12.
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    requires_python = data["project"]["requires-python"]
    assert requires_python == ">=3.13", requires_python
