from agent_context.cli import main


def test_main_with_no_args_returns_zero():
    assert main([]) == 0


def test_package_is_importable():
    import agent_context

    assert agent_context.__name__ == "agent_context"
