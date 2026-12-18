from alembic.script import ScriptDirectory

from app.db.migrate import _config, code_heads


def test_fast_head_check_matches_alembic():
    # The quick start-up check reads migration numbers from the files; it must agree with Alembic itself.
    assert code_heads() == set(ScriptDirectory.from_config(_config()).get_heads())
