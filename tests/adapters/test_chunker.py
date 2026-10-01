from agent_context.adapters.chunker import CHUNKER_VERSION, chunk_markdown


def test_chunker_version_is_v1():
    assert CHUNKER_VERSION == "v1"


def test_empty_body_returns_no_chunks():
    assert chunk_markdown("", body_start_line=1) == ()


def test_whitespace_only_body_returns_no_chunks():
    assert chunk_markdown("   \n\n  \n", body_start_line=1) == ()


def test_small_body_without_headings_is_a_single_chunk():
    body = "Just one short paragraph.\n"
    chunks = chunk_markdown(body, body_start_line=5)
    assert len(chunks) == 1
    assert chunks[0].ordinal == 0
    assert chunks[0].heading_path == ()
    assert chunks[0].text == "Just one short paragraph."
    assert chunks[0].start_line == 5
    assert chunks[0].end_line == 6


def test_headings_split_into_separate_chunks_with_heading_path():
    body = "# Title\n\nIntro paragraph.\n\n## Section A\n\nContent A.\n\n## Section B\n\nContent B.\n"
    chunks = chunk_markdown(body, body_start_line=1, max_chars=1500)
    heading_paths = [c.heading_path for c in chunks]
    assert ("Title",) in heading_paths
    assert ("Title", "Section A") in heading_paths
    assert ("Title", "Section B") in heading_paths
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))


def test_preamble_before_first_heading_gets_empty_heading_path():
    body = "Preamble text.\n\n# First Heading\n\nBody.\n"
    chunks = chunk_markdown(body, body_start_line=1)
    assert chunks[0].heading_path == ()
    assert "Preamble text." in chunks[0].text
    assert chunks[1].heading_path == ("First Heading",)


def test_oversized_segment_is_split_at_newlines_without_exceeding_max_chars():
    lines = [f"line number {i} with some padding text" for i in range(50)]
    body = "# Heading\n\n" + "\n".join(lines) + "\n"
    chunks = chunk_markdown(body, body_start_line=1, max_chars=200)
    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk.text) <= 200
        assert chunk.heading_path == ("Heading",)


def test_single_overlong_line_is_hard_cut_without_raising():
    body = "x" * 5000 + "\n"
    chunks = chunk_markdown(body, body_start_line=1, max_chars=1000)
    assert len(chunks) == 5
    for chunk in chunks:
        assert len(chunk.text) <= 1000
    assert "".join(c.text for c in chunks) == "x" * 5000


def test_chunk_line_numbers_are_within_body_bounds():
    body = "# A\n\nFirst.\n\n# B\n\nSecond.\n"
    chunks = chunk_markdown(body, body_start_line=10)
    for chunk in chunks:
        assert chunk.start_line >= 10
        assert chunk.end_line >= chunk.start_line
