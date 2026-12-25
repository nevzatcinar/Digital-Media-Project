from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_docker_build_context_excludes_secrets_and_local_state():
    dockerignore = PROJECT_ROOT / ".dockerignore"

    assert dockerignore.is_file(), (
        "A .dockerignore file is required to keep secret and local state files "
        "out of Docker build contexts."
    )

    patterns = {
        line.strip()
        for line in dockerignore.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }

    required_patterns = {
        ".env",
        ".env.*",
        ".git",
        ".venv",
        ".pytest_cache",
        "__pycache__",
        "data/*.db",
    }

    missing_patterns = required_patterns - patterns
    assert not missing_patterns, (
        "Docker build context must exclude these paths: "
        + ", ".join(sorted(missing_patterns))
    )
