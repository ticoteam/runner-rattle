"""Change two generated receipts after selection but before SQLite purge."""
from pathlib import Path
import sqlite3
import sys

source = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(source))
import supervisor

assert Path(supervisor.__file__).resolve() == source / "supervisor.py"
original = supervisor.Processes.action


def action(self, request):
    answer = original(self, request)
    if (request.get("op") != "sqlite" or request.get("directory") != "state-test" or
            request.get("statements") != [["old", ["synced", 200, 3]]]):
        return answer
    marker = self.root / "selected"
    assert not marker.exists()
    assert [item["id"] for item in answer["rows"]] == ["active", "replacement", "remove"]
    path = self.root / "state-test/runner.sqlite"
    assert path.is_file() and not path.is_symlink() and path.resolve() == path
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("UPDATE attempts SET phase='running' WHERE id='active'")
            db.execute("DELETE FROM attempts WHERE id='replacement'")
            db.execute("INSERT INTO attempts(id,payload,phase) VALUES('replacement','{}','synced')")
            db.execute("UPDATE events SET payload=? WHERE attempt_id='replacement'", ('{"text":"new"}',))
            db.execute("UPDATE inputs SET message_id='new' WHERE attempt_id='replacement'")
    finally:
        db.close()
    marker.touch()
    return answer


supervisor.Processes.action = action
sys.exit(supervisor.main())
