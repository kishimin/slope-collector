import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { DatabaseSync } from 'node:sqlite';
import { test } from 'node:test';
import worker from './worker.mjs';

const migration = readFileSync(new URL('./migrations/0001_record_totals.sql', import.meta.url), 'utf8');

function fixture({ readBudget = false } = {}) {
  const sql = new DatabaseSync(':memory:');
  sql.exec(`
    CREATE TABLE sources(id INTEGER, name TEXT);
    CREATE TABLE group_history(source_id INTEGER, formed_year INTEGER, current_name_since INTEGER);
    CREATE TABLE entities(id INTEGER, source_id INTEGER, name TEXT, is_active INTEGER,
      external_key TEXT, created_at TEXT, updated_at TEXT);
    CREATE TABLE member_profiles(entity_id INTEGER, roman_name TEXT, date_of_birth TEXT,
      birthplace TEXT, blood_type TEXT, height TEXT, joining_period TEXT, graduate_date TEXT,
      abbreviation TEXT);
    CREATE TABLE records(id INTEGER, entity_id INTEGER, title TEXT, body TEXT, source_url TEXT,
      published_at TEXT);
    CREATE TABLE assets(id INTEGER, record_id INTEGER, source_url TEXT, position INTEGER);
    INSERT INTO sources VALUES (1, 'Group');
    INSERT INTO group_history VALUES (1, 2015, 2019);
    INSERT INTO entities VALUES (1, 1, 'Member', 1, 'key', '2025-01-01 00:00:00', '2025-01-01 00:00:00');
    INSERT INTO member_profiles(entity_id, birthplace, joining_period) VALUES (1, 'Tokyo', '5');
    INSERT INTO records VALUES
      (1, 1, 'First', 'One', 'https://example.test/1', '2025-01-01 14:59:59.000000'),
      (2, 1, 'Second', 'Two', 'https://example.test/2', '2025-01-01 15:00:00.000000'),
      (3, 1, 'Third', 'Three', 'https://example.test/3', '2025-01-02 15:00:00.000000');
    INSERT INTO assets VALUES (1, 2, 'https://example.test/image', 0);
  `);
  sql.exec(migration);
  const DB = {
    prepare(statement) {
      if (readBudget && /count\(\*\)\s+AS total FROM records/i.test(statement)) {
        throw new Error('Record list scanned the records table for its total');
      }
      const query = sql.prepare(statement);
      return {
        bind(...params) {
          return {
            async all() { return { results: query.all(...params) }; },
            async first() { return query.get(...params) ?? null; },
          };
        },
      };
    },
    async batch(statements) {
      return Promise.all(statements.map((statement) => statement.all()));
    },
  };
  return (path, { token = 'local-test', method = 'GET', configured = true, publicRead = false } = {}) =>
    worker.fetch(new Request(`https://example.test${path}`, {
      method,
      headers: { Authorization: `Bearer ${token}` },
    }), { DB, PREVIEW_TOKEN: configured ? 'local-test' : undefined, PUBLIC_READ_API: publicRead ? 'true' : undefined });
}

test('requires a preview token before reading D1', async () => {
  const fetch = fixture();
  assert.equal((await fetch('/sources', { token: 'invalid' })).status, 401);
  assert.equal((await fetch('/sources', { configured: false })).status, 401);
  assert.equal((await fetch('/sources', { method: 'POST' })).status, 405);
});

test('preserves the public source and entity shapes and exposes metadata separately', async () => {
  const fetch = fixture();
  const json = async (path) => (await fetch(path)).json();
  assert.deepEqual(await json('/health'), { status: 'ok' });
  assert.deepEqual(await json('/sources'), { sources: [{ id: 1, name: 'Group' }] });
  assert.equal((await json('/sources/1/history')).formed_year, 2015);
  assert.equal((await json('/entities?source_id=1')).entities[0].is_active, true);
  assert.equal((await json('/entities')).entities.length, 1);
  assert.equal((await json('/entities/all')).entities[0].created_at, '2025-01-01T00:00:00Z');
  assert.equal((await json('/entities/1')).name, 'Member');
  assert.equal((await json('/entities/1/profile')).birthplace, 'Tokyo');
  for (const route of ['/missing', '/sources/2/history', '/entities?source_id=2',
    '/entities/2', '/entities/2/profile', '/entities/2/records', '/records/99']) {
    assert.equal((await fetch(route)).status, 404, route);
  }
});

test('supports filtered pagination and Tokyo dates on the per-entity endpoint', async () => {
  const fetch = fixture();
  const response = await fetch('/records?entity_id=1&from=2025-01-01&to=2025-01-01&limit=1&offset=1');
  const payload = await response.json();
  assert.deepEqual(payload.pagination, { limit: 1, offset: 1, total: 2 });
  assert.equal(payload.records[0].id, 1);
  const tokyo = await (await fetch('/entities/1/records?from=2025-01-02&to=2025-01-02')).json();
  assert.deepEqual(tokyo.records, [{ id: 2, title: 'Second', body: 'Two' }]);
  const record = await (await fetch('/records/2')).json();
  assert.equal(record.body, 'Two');
  assert.equal(record.assets[0].position, 0);
  assert.equal((await (await fetch('/records')).json()).pagination.total, 3);
});

test('rejects invalid inputs and reversed date ranges', async () => {
  const fetch = fixture();
  for (const route of ['/records?limit=101', '/records?offset=-1', '/entities/0',
    '/records?from=2025-02-29', '/records?to=bad', '/entities?source_id=1.4']) {
    assert.equal((await fetch(route)).status, 422, route);
  }
  assert.equal((await fetch('/records?from=2025-02-01&to=2025-01-01')).status, 400);
  assert.equal((await fetch('/entities/1/records?from=0001-01-01')).status, 400);
});

test('unfiltered and entity totals avoid scanning articles', async () => {
  const fetch = fixture({ readBudget: true });
  for (const [query, total] of [['', 3], ['?entity_id=1', 3], ['?entity_id=99', 0]]) {
    const response = await fetch(`/records${query}`);
    assert.equal(response.status, 200);
    assert.equal((await response.json()).pagination.total, total);
  }
});

test('stored totals follow article insertion, deletion and member moves atomically', () => {
  const db = new DatabaseSync(':memory:');
  db.exec('CREATE TABLE records(id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL)');
  db.exec('INSERT INTO records VALUES (1, 1), (2, 1)');
  db.exec(migration);
  db.exec('INSERT INTO records VALUES (3, 2)');
  db.exec('UPDATE records SET entity_id = 2 WHERE id = 2');
  db.exec('DELETE FROM records WHERE id = 1');
  const totals = () => db.prepare('SELECT total FROM record_totals ORDER BY entity_id').all().map((row) => row.total);
  assert.deepEqual(totals(), [2, 0, 2]);
  db.exec('BEGIN; DELETE FROM records; ROLLBACK;');
  assert.deepEqual(totals(), [2, 0, 2]);
});


test('production consumers read existing endpoints without a token', async () => {
  const fetch = fixture();
  const publicRequest = { configured: false, publicRead: true };
  for (const route of ['/health', '/sources', '/entities', '/entities/all', '/records?limit=1', '/records/2']) {
    assert.equal((await fetch(route, publicRequest)).status, 200, route);
  }
  for (const route of ['/entities/1/profile', '/sources/1/history']) {
    assert.equal((await fetch(route, publicRequest)).status, 401, route);
  }
  assert.equal((await fetch('/records', { ...publicRequest, method: 'POST' })).status, 405);
});
