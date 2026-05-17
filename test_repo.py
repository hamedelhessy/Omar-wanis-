"""Simple smoke test for the repository."""

import json
from pathlib import Path


def test_repo():
    repo_root = Path(__file__).parent
    expected_files = ["README.md", "DESIGN.md", "workflow.json"]

    print("Testing GitHub repo contents...")
    for name in expected_files:
        path = repo_root / name
        assert path.exists(), f"Missing file: {name}"
        print(f"  OK  {name} ({path.stat().st_size} bytes)")

    with (repo_root / "workflow.json").open() as f:
        workflow = json.load(f)
    assert "nodes" in workflow, "workflow.json missing 'nodes' key"
    print(f"  OK  workflow.json parsed ({len(workflow['nodes'])} nodes)")

    print("All checks passed.")


if __name__ == "__main__":
    test_repo()
