import type { FeedQuery, Role, TradeType } from '#lib/api/types.js';

/** Feed filters live in the URL, so a filtered feed can be bookmarked and shared. */

const LISTS = ['form', 'trade_type', 'role'] as const;
const FLAGS = ['exclude_planned', 'holdings'] as const;

export function queryFromParams(params: Pick<URLSearchParams, 'get' | 'getAll'>): FeedQuery {
	const query: FeedQuery = {};
	const forms = params
		.getAll('form')
		.filter((f): f is '3' | '4' | '5' => ['3', '4', '5'].includes(f));
	if (forms.length) query.form = forms;
	const types = params.getAll('trade_type') as TradeType[];
	if (types.length) query.trade_type = types;
	const roles = params.getAll('role') as Role[];
	if (roles.length) query.role = roles;
	const minValue = Number(params.get('min_value'));
	if (params.get('min_value') && Number.isFinite(minValue)) query.min_value = minValue;
	for (const key of ['since', 'until'] as const) {
		const value = params.get(key);
		if (value && /^\d{4}-\d{2}-\d{2}$/.test(value)) query[key] = value;
	}
	for (const key of FLAGS) if (params.get(key) === 'true') query[key] = true;
	const derivative = params.get('derivative');
	if (derivative === 'true' || derivative === 'false') query.derivative = derivative === 'true';
	const sort = params.get('sort');
	if (sort === 'txn_date' || sort === 'value') query.sort = sort;
	if (params.get('order') === 'asc') query.order = 'asc';
	for (const key of ['issuer_id', 'filer_id'] as const) {
		const id = Number(params.get(key));
		if (params.get(key) && Number.isInteger(id) && id > 0) query[key] = id;
	}
	return query;
}

/** URL parameters for a query, leaving out defaults. */
export function paramsFromQuery(query: FeedQuery): URLSearchParams {
	const params = new URLSearchParams();
	for (const key of LISTS) for (const value of query[key] ?? []) params.append(key, value);
	if (query.min_value) params.set('min_value', String(query.min_value));
	if (query.since) params.set('since', query.since);
	if (query.until) params.set('until', query.until);
	for (const key of FLAGS) if (query[key]) params.set(key, 'true');
	if (query.derivative !== undefined && query.derivative !== null)
		params.set('derivative', String(query.derivative));
	if (query.sort && query.sort !== 'public') params.set('sort', query.sort);
	if (query.order === 'asc') params.set('order', 'asc');
	for (const key of ['issuer_id', 'filer_id'] as const)
		if (query[key]) params.set(key, String(query[key]));
	return params;
}

/** The most rows the server exports in one CSV. */
export const CSV_MAX_ROWS = 100_000;

export function csvUrl(query: FeedQuery, maxRows = CSV_MAX_ROWS): string {
	const params = paramsFromQuery(query);
	params.set('max_rows', String(maxRows));
	return `/api/insider/transactions.csv?${params}`;
}

export function toggle<T>(list: T[] | undefined, value: T): T[] {
	const current = list ?? [];
	return current.includes(value) ? current.filter((v) => v !== value) : [...current, value];
}
