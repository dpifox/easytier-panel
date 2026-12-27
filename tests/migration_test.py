import importlib.util
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
temp_dir = tempfile.TemporaryDirectory(prefix='etcc-v06-migration-')
DB = Path(temp_dir.name) / 'old.db'
con = sqlite3.connect(DB)
con.executescript('''
CREATE TABLE users(id TEXT PRIMARY KEY,email TEXT UNIQUE NOT NULL,display_name TEXT NOT NULL,password_hash TEXT NOT NULL,created_at TEXT NOT NULL,disabled INTEGER NOT NULL DEFAULT 0);
CREATE TABLE networks(id TEXT PRIMARY KEY,team_id TEXT NOT NULL,name TEXT NOT NULL,network_name TEXT NOT NULL,description TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
CREATE TABLE machines(id TEXT PRIMARY KEY,team_id TEXT NOT NULL,name TEXT NOT NULL,hostname TEXT NOT NULL DEFAULT '',os TEXT NOT NULL DEFAULT '',agent_token_hash TEXT,agent_status TEXT NOT NULL DEFAULT 'pending',last_seen_at TEXT,agent_version TEXT NOT NULL DEFAULT '',core_version TEXT NOT NULL DEFAULT '',core_running INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL);
CREATE TABLE agent_packages(id TEXT PRIMARY KEY,team_id TEXT NOT NULL,version TEXT NOT NULL,target TEXT NOT NULL,file_name TEXT NOT NULL,storage_name TEXT NOT NULL,sha256 TEXT NOT NULL,size_bytes INTEGER NOT NULL,uploaded_by TEXT NOT NULL,created_at TEXT NOT NULL,UNIQUE(team_id,version,target));
CREATE TABLE network_links(id TEXT PRIMARY KEY,team_id TEXT NOT NULL,name TEXT NOT NULL,network_a_id TEXT NOT NULL,network_b_id TEXT NOT NULL,gateway_instance_a_id TEXT NOT NULL,gateway_instance_b_id TEXT NOT NULL,policy TEXT NOT NULL,allowed_cidrs_json TEXT NOT NULL DEFAULT '[]',status TEXT NOT NULL DEFAULT 'design_only',created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
INSERT INTO networks(id,team_id,name,network_name,description,created_at,updated_at) VALUES('n1','t1','Office','smoke','office-main','2026-01-01','2026-01-01');
''')
con.commit()
con.close()
os.environ['DATABASE_PATH'] = str(DB)
os.environ['BACKUP_DIR']=str(DB.parent/'backup')
os.environ['AGENT_PACKAGES_DIR']=str(DB.parent/'packages')
os.environ['JWT_SECRET'] = 'migration-test-secret'
sys.path.insert(0, str(ROOT / "app"))
spec = importlib.util.spec_from_file_location('etcc_migration_server', ROOT / 'app' / 'server.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.init_db()
con = sqlite3.connect(DB)
con.row_factory = sqlite3.Row
network = con.execute("SELECT network_name,description FROM networks WHERE id='n1'").fetchone()
user_columns = {r['name'] for r in con.execute('PRAGMA table_info(users)')}
machine_columns = {r['name'] for r in con.execute('PRAGMA table_info(machines)')}
package_columns = {r['name'] for r in con.execute('PRAGMA table_info(agent_packages)')}
link_columns = {r['name'] for r in con.execute('PRAGMA table_info(network_links)')}
assert network['network_name'] == 'office-main' and network['description'] == 'smoke', dict(network)
assert 'token_version' in user_columns
assert 'cli_version' in machine_columns
assert {'has_core','has_cli','manifest_json'}.issubset(package_columns)
assert {'applied_at','last_error','last_result_json'}.issubset(link_columns)
assert con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='network_link_snapshots'").fetchone() is not None
snapshot_columns = {r['name'] for r in con.execute('PRAGMA table_info(network_link_snapshots)')}
assert {'original_a_toml','original_b_toml','applied_a_sha256','applied_b_sha256'}.issubset(snapshot_columns)
con.close()
probe = module.db_connect()
probe.execute('CREATE TABLE IF NOT EXISTS transaction_probe(value TEXT)')
probe.commit()
try:
    with probe:
        probe.execute("INSERT INTO transaction_probe(value) VALUES('rollback-me')")
        raise RuntimeError('force rollback')
except RuntimeError:
    pass
assert probe.execute('SELECT COUNT(*) FROM transaction_probe').fetchone()[0] == 0
probe.close()
print('MIGRATION TEST PASSED: v0.6.0 network fields repaired, v0.8.0 interconnect migration added and DB context transactions roll back atomically.')
