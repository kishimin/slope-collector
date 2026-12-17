import { timingSafeEqual } from 'node:crypto';

const entityFields = 'id, source_id, name, is_active';
const recordFields = 'id, entity_id, title, body, source_url, published_at';
const recordOrder = 'ORDER BY published_at DESC, id DESC';
const profileFields = 'entity_id, roman_name, date_of_birth, birthplace, blood_type, height, joining_period, graduate_date, abbreviation';

function json(data, status = 200, headers = {}) {
  return Response.json(data, { status, headers: { 'Cache-Control': 'private, no-store', ...headers } });
}

function error(status, code, message) {
  return json({ code, message }, status);
}

function notFound() {
  return error(404, 'NOT_FOUND', 'Requested resource does not exist.');
}

function validation(field) {
  throw json({
    code: 'VALIDATION_ERROR',
    message: 'Request validation failed.',
    errors: [{ field, message: 'Invalid value.' }],
  }, 422);
}

function integer(value, field, min = 1, max = Number.MAX_SAFE_INTEGER) {
  const number = Number(value);
  if (!/^\+?\d+$/.test(value) || !Number.isSafeInteger(number) || number < min || number > max) {
    validation(field);
  }
  return number;
}

function date(value, field) {
  if (value === null) return null;
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith('0000')) validation(field);
  const timestamp = new Date(value);
  if (Number.isNaN(timestamp.getTime()) || timestamp.toISOString().slice(0, 10) !== value) {
    validation(field);
  }
  return value;
}

function dateFilters(search, tokyo, conditions, parameters) {
  const from = date(search.get('from'), 'from');
  const to = date(search.get('to'), 'to');
  if (from && to && from > to) {
    throw error(400, 'BAD_REQUEST', 'The start date must not be after the end date.');
  }
  if (tokyo && from === '0001-01-01') {
    throw error(400, 'BAD_REQUEST', 'The start date is outside the supported UTC range.');
  }
  if (from) {
    conditions.push('published_at >= ?');
    parameters.push(tokyo
      ? new Date(`${from}T00:00:00+09:00`).toISOString().slice(0, 19).replace('T', ' ')
      : `${from} 00:00:00`);
  }
  if (to) {
    conditions.push('published_at <= ?');
    parameters.push(`${to} ${tokyo ? '14' : '23'}:59:59.999999`);
  }
}

function utc(value) {
  return value.replace(' ', 'T').replace(/\.000000$/, '') + 'Z';
}

function entity(row) {
  return { ...row, is_active: Boolean(row.is_active) };
}

function record(row) {
  return { ...row, published_at: utc(row.published_at) };
}

function statement(db, sql, parameters = []) {
  return db.prepare(sql).bind(...parameters);
}

async function rows(db, sql, parameters) {
  return (await statement(db, sql, parameters).all()).results;
}

function first(db, sql, parameters) {
  return statement(db, sql, parameters).first();
}

async function entityById(db, id) {
  return first(db, `SELECT ${entityFields} FROM entities WHERE id = ?`, [id]);
}

async function listEntities(db, search) {
  const source = search.get('source_id');
  const sql = `SELECT ${entityFields} FROM entities`;
  if (source === null) {
    return json({ entities: (await rows(db, `${sql} ORDER BY id`)).map(entity) });
  }
  const id = integer(source, 'source_id');
  if (!await first(db, 'SELECT id FROM sources WHERE id = ?', [id])) return notFound();
  const result = await rows(db, `${sql} WHERE source_id = ? ORDER BY id`, [id]);
  return json({ entities: result.map(entity) });
}

async function listRecords(db, search) {
  const limit = integer(search.get('limit') ?? '20', 'limit', 1, 100);
  const offset = integer(search.get('offset') ?? '0', 'offset', 0);
  const conditions = [];
  const parameters = [];
  const entityParam = search.get('entity_id');
  const entityId = entityParam === null ? null : integer(entityParam, 'entity_id');
  if (entityId !== null) {
    conditions.push('entity_id = ?');
    parameters.push(entityId);
  }
  dateFilters(search, false, conditions, parameters);
  const where = conditions.length === 0 ? '' : `WHERE ${conditions.join(' AND ')}`;
  const filteredByDate = search.has('from') || search.has('to');
  const totalStatement = filteredByDate
    ? statement(db, `SELECT count(*) AS total FROM records ${where}`, parameters)
    : statement(db, 'SELECT total FROM record_totals WHERE entity_id = ?', [entityId ?? 0]);
  const [list, count] = await db.batch([
    statement(db, `SELECT ${recordFields} FROM records ${where} ${recordOrder} LIMIT ? OFFSET ?`,
      [...parameters, limit, offset]),
    totalStatement,
  ]);
  return json({
    records: list.results.map(record),
    pagination: { limit, offset, total: count.results[0]?.total ?? 0 },
  });
}

async function entityRoute(db, id, action, search) {
  if (action === 'profile') {
    const profile = await first(db, `SELECT ${profileFields} FROM member_profiles WHERE entity_id = ?`, [id]);
    return profile ? json(profile) : notFound();
  }
  const member = await entityById(db, id);
  if (!member) return notFound();
  if (!action) return json(entity(member));
  const conditions = ['entity_id = ?'];
  const parameters = [id];
  dateFilters(search, true, conditions, parameters);
  const records = await rows(
    db, `SELECT id, title, body FROM records WHERE ${conditions.join(' AND ')} ${recordOrder}`, parameters,
  );
  return json({ records });
}

async function route(db, url) {
  switch (url.pathname) {
    case '/health':
      await first(db, 'SELECT id FROM sources LIMIT 1');
      return json({ status: 'ok' });
    case '/sources':
      return json({ sources: await rows(db, 'SELECT id, name FROM sources ORDER BY id') });
    case '/entities':
      return listEntities(db, url.searchParams);
    case '/entities/all': {
      const result = await rows(db, `SELECT ${entityFields}, external_key, created_at, updated_at FROM entities ORDER BY id`);
      return json({ entities: result.map((row) => ({
        ...entity(row),
        created_at: utc(row.created_at),
        updated_at: utc(row.updated_at),
      })) });
    }
    case '/records':
      return listRecords(db, url.searchParams);
  }

  const source = /^\/sources\/([^/]+)\/history$/.exec(url.pathname);
  if (source) {
    const id = integer(source[1], 'source_id');
    const history = await first(db, 'SELECT source_id, formed_year, current_name_since FROM group_history WHERE source_id = ?', [id]);
    return history ? json(history) : notFound();
  }
  const member = /^\/entities\/([^/]+)(?:\/(records|profile))?$/.exec(url.pathname);
  if (member) return entityRoute(db, integer(member[1], 'entity_id'), member[2], url.searchParams);

  const detail = /^\/records\/([^/]+)$/.exec(url.pathname);
  if (!detail) return notFound();
  const id = integer(detail[1], 'record_id');
  const row = await first(db, `SELECT ${recordFields} FROM records WHERE id = ?`, [id]);
  if (!row) return notFound();
  const assets = await rows(db, 'SELECT id, source_url, position FROM assets WHERE record_id = ? ORDER BY position, id', [id]);
  return json({ ...record(row), assets });
}

function authorized(request, token) {
  const header = request.headers.get('Authorization') ?? '';
  if (!token || !/^Bearer /i.test(header)) return false;
  const supplied = Buffer.from(header.slice(7));
  const expected = Buffer.from(token);
  return supplied.length === expected.length && timingSafeEqual(supplied, expected);
}

function publicRead(pathname) {
  return /^\/(?:health|sources|entities(?:\/all|\/\d+(?:\/records)?)?|records(?:\/\d+)?)$/.test(pathname);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const allowsPublicReading = env.PUBLIC_READ_API === 'true' && publicRead(url.pathname);
    if (!allowsPublicReading && !authorized(request, env.PREVIEW_TOKEN)) {
      return json({ code: 'UNAUTHORIZED', message: 'Authentication required.' }, 401,
        { 'WWW-Authenticate': 'Bearer' });
    }
    if (request.method !== 'GET') {
      return json({ code: 'METHOD_NOT_ALLOWED', message: 'Method Not Allowed' }, 405, { Allow: 'GET' });
    }
    try {
      return await route(env.DB, url);
    } catch (cause) {
      if (cause instanceof Response) return cause;
      return error(503, 'DATABASE_UNAVAILABLE', 'Database unavailable.');
    }
  },
};
