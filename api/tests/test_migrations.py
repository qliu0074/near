from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text


def test_migration_preserves_existing_usage_and_adds_defaults(tmp_path,monkeypatch):
    from app import config
    from dataclasses import replace
    settings=replace(config.Settings(),database_url=f'sqlite:///{tmp_path}/migration.db')
    monkeypatch.setattr(config,'Settings',lambda:settings)
    cfg=Config('alembic.ini')
    command.upgrade(cfg,'0001')
    engine=create_engine(settings.database_url)
    with engine.begin() as db:
        db.execute(text("INSERT INTO users(id,email,used,reserved) VALUES ('owner','test@example.com',123,45)"))
        db.execute(text("INSERT INTO companions(id,owner,name,kind,profile,portrait_count) VALUES ('companion','owner','Test','human','Original',0)"))
    command.upgrade(cfg,'head')
    with engine.connect() as db:
        assert db.execute(text('SELECT used,reserved FROM site_budget WHERE id=1')).one()==(123,45)
        assert db.execute(text('SELECT version FROM companions')).scalar()==1
        assert db.execute(text('SELECT email FROM users')).scalar()=='test@example.com'
    command.check(cfg)
    engine.dispose()


def test_read_indexes_upgrade_and_rollback(tmp_path, monkeypatch):
    from app import config
    from dataclasses import replace
    settings = replace(config.Settings(), database_url=f'sqlite:///{tmp_path}/indexes.db')
    monkeypatch.setattr(config, 'Settings', lambda: settings)
    cfg = Config('alembic.ini')
    command.upgrade(cfg, '0002')
    engine = create_engine(settings.database_url)
    with engine.begin() as db:
        db.execute(text("INSERT INTO events(owner,kind,entity) VALUES ('user','message.created','one')"))
    for revision, migrate in [('head', command.upgrade), ('0002', command.downgrade), ('head', command.upgrade)]:
        migrate(cfg, revision)
        with engine.connect() as db:
            assert db.scalar(text("SELECT entity FROM events WHERE owner='user'")) == 'one'
            for table, columns in [('messages', ['owner', 'companion', 'created', 'id']),
                                   ('calls', ['owner', 'created']), ('operations', ['owner', 'created']),
                                   ('events', ['owner', 'id'])]:
                keys = [idx['column_names'] for idx in inspect(db).get_indexes(table)]
                assert (columns in keys) == (revision == 'head')
                assert (['owner'] in keys) == (revision == '0002')
    command.check(cfg)
    engine.dispose()
