import type { CurveStats, PeriodReport } from '#lib/api/types.js';
import { integer, percent, ratioText, share, signedPercent } from '#lib/format.js';

/** Backtest pages: metric definitions (NF-U2), statuses, and forms from parameter schemas. */

export const STATUS_LABELS: Record<string, string> = {
	queued: 'Queued',
	running: 'Running',
	cancelling: 'Cancelling',
	succeeded: 'Done',
	failed: 'Failed',
	cancelled: 'Cancelled'
};

export const ACTIVE = new Set(['queued', 'running', 'cancelling']);

export interface Metric {
	id: string;
	label: string;
	/** What it is, and which dates it uses (NF-U2). */
	help: string;
	value: (p: PeriodReport) => number | null | undefined;
	format: (v: number | null | undefined) => string;
}

const DAILY =
	'Daily values are each trading day’s close; the period runs from its first trading day to its last.';

export const METRICS: Metric[] = [
	{
		id: 'total_return',
		label: 'Total return',
		help: `Growth of equity over the period, costs and dividends in. ${DAILY}`,
		value: (p) => p.total_return,
		format: signedPercent
	},
	{
		id: 'cagr',
		label: 'Annual growth (CAGR)',
		help: 'The total return as a compound rate per calendar year of the period.',
		value: (p) => p.cagr,
		format: signedPercent
	},
	{
		id: 'excess_return',
		label: 'Vs benchmark',
		help: 'Total return minus the benchmark’s over the same trading days (bought at the period’s first price, held).',
		value: (p) => p.excess_return,
		format: signedPercent
	},
	{
		id: 'volatility',
		label: 'Volatility',
		help: 'Standard deviation of daily returns, annualized (×√252).',
		value: (p) => p.volatility,
		format: percent
	},
	{
		id: 'sharpe',
		label: 'Sharpe ratio',
		help: 'Average daily return over the cash rate, divided by its standard deviation, annualized.',
		value: (p) => p.sharpe,
		format: ratioText
	},
	{
		id: 'sortino',
		label: 'Sortino ratio',
		help: 'As Sharpe, but divided by the deviation of the days below the cash rate only.',
		value: (p) => p.sortino,
		format: ratioText
	},
	{
		id: 'max_drawdown',
		label: 'Max drawdown',
		help: 'The deepest fall of equity from a running peak to a later trough, by daily closes.',
		value: (p) => p.max_drawdown,
		format: signedPercent
	},
	{
		id: 'beta',
		label: 'Beta',
		help: 'Daily returns regressed on the benchmark’s: how much the strategy moved with it.',
		value: (p) => p.beta,
		format: ratioText
	},
	{
		id: 'alpha',
		label: 'Alpha',
		help: 'The regression’s intercept, annualized, over the cash rate: return not explained by the benchmark.',
		value: (p) => p.alpha,
		format: signedPercent
	},
	{
		id: 'exposure',
		label: 'Exposure',
		help: 'Average share of equity invested at each day’s close.',
		value: (p) => p.exposure,
		format: share
	},
	{
		id: 'turnover',
		label: 'Turnover',
		help: 'Dollars bought and sold, halved, over the average equity, per year.',
		value: (p) => p.turnover,
		format: share
	},
	{
		id: 'trades_opened',
		label: 'Positions opened',
		help: 'Positions first bought in the period (by entry date).',
		value: (p) => p.trades_opened,
		format: integer
	},
	{
		id: 'trades',
		label: 'Positions closed',
		help: 'Positions sold out in the period (by exit date).',
		value: (p) => p.trades,
		format: integer
	},
	{
		id: 'hit_rate',
		label: 'Hit rate',
		help: 'Share of the positions closed in the period that gained, costs in.',
		value: (p) => p.hit_rate,
		format: share
	},
	{
		id: 'average_trade',
		label: 'Average position',
		help: 'Average return of the positions closed in the period, from entry open to exit, costs in.',
		value: (p) => p.average_trade,
		format: signedPercent
	}
];

/** The plain-curve metrics, for as-held and benchmarks. */
export const CURVE_METRICS = METRICS.filter((m) =>
	['total_return', 'cagr', 'volatility', 'sharpe', 'max_drawdown'].includes(m.id)
);

export function curveValue(id: string, c: CurveStats | null | undefined): number | null {
	if (!c) return null;
	const v = (c as unknown as Record<string, unknown>)[id];
	return typeof v === 'number' ? v : null;
}

/** Text for the bias report's outcomes. */
export const OUTCOME_LABELS: Record<string, { label: string; help: string }> = {
	entered: { label: 'Bought', help: 'Signals the strategy acted on.' },
	unresolved: {
		label: 'No security',
		help: 'The disclosed security couldn’t be identified: an unmapped CUSIP, or a company without a ticker.'
	},
	no_prices: {
		label: 'No price history',
		help: 'The security has no prices: delisted names are often missing from free price data.'
	},
	price_mismatch: {
		label: 'Prices don’t match',
		help: 'Its prices probably belong to another security, so they were not used.'
	},
	no_bar: { label: 'No price then', help: 'No price within a few days of the entry date.' },
	capacity: {
		label: 'No room',
		help: 'Every position slot was taken, or there was no cash left.'
	},
	already_held: {
		label: 'Already held',
		help: 'An open position in the security already; its hold was extended.'
	},
	pending: { label: 'Too late', help: 'Public too close to the end of the period to buy.' }
};

export const EXIT_LABELS: Record<string, string> = {
	hold: 'Hold period over',
	rebalance: 'Rebalanced',
	missing_prices: 'Prices stopped (sold at last price)',
	write_off: 'Prices stopped (written off)',
	open: 'Still held'
};

// --- forms from JSON Schema ----------------------------------------------------------------

interface SchemaNode {
	type?: string;
	format?: string;
	enum?: unknown[];
	const?: unknown;
	items?: SchemaNode;
	anyOf?: SchemaNode[];
	minimum?: number;
	maximum?: number;
	exclusiveMinimum?: number;
	exclusiveMaximum?: number;
	minLength?: number;
	minItems?: number;
	default?: unknown;
	description?: string;
	title?: string;
	$ref?: string;
}

export type FieldKind =
	'boolean' | 'number' | 'integer' | 'date' | 'choice' | 'choices' | 'text' | 'list';

export interface Field {
	name: string;
	label: string;
	help: string;
	kind: FieldKind;
	required: boolean;
	nullable: boolean;
	options: string[];
	min?: number;
	max?: number;
	default: unknown;
	/** Grouped with the period and costs every run takes, or the strategy's own. */
	common: boolean;
}

/** Parameters every run takes (``RunParams``), in the order the form shows them. */
export const COMMON = [
	'start',
	'end',
	'holdout_from',
	'capital',
	'cost_bps',
	'slippage_bps',
	'cash_rate',
	'on_missing_prices',
	'benchmarks'
];

const LABELS: Record<string, string> = {
	start: 'Start',
	end: 'End',
	holdout_from: 'Holdout from',
	capital: 'Capital ($)',
	cost_bps: 'Costs (bps per side)',
	slippage_bps: 'Slippage (bps per side)',
	cash_rate: 'Cash return (annual)',
	on_missing_prices: 'When prices stop',
	benchmarks: 'Benchmarks',
	max_positions: 'Most positions',
	max_weight: 'Largest position',
	hold_days: 'Hold (trading days)',
	ceo_cfo_value: 'Or CEO/CFO bought ($)',
	min_value: 'Bought at least ($)',
	min_aum: 'Managers with at least ($)',
	top_n: 'Top N',
	max_holdings: 'Largest holdings only',
	days_after_quarter: 'Days after quarter end',
	manager: 'Manager CIK',
	managers: 'Manager CIKs',
	members: 'Members (Bioguide IDs)',
	owners: 'Whose trades',
	asset_classes: 'Assets',
	min_amount: 'Amount at least ($)',
	amount: 'Weigh by amount'
};

function labelOf(name: string): string {
	if (LABELS[name]) return LABELS[name];
	const words = name.replace(/_/g, ' ');
	return words.charAt(0).toUpperCase() + words.slice(1);
}

function resolve(node: SchemaNode, defs: Record<string, SchemaNode>): SchemaNode {
	if (node.$ref) return defs[node.$ref.split('/').pop() ?? ''] ?? node;
	return node;
}

/** A schema value (a default, an enum member) as form text. */
function text(value: unknown): string {
	return typeof value === 'string' ? value : JSON.stringify(value);
}

function enumOf(node: SchemaNode | undefined): string[] | null {
	if (!node) return null;
	if (node.enum) return node.enum.map(text);
	if (node.const !== undefined) return [text(node.const)];
	if (node.anyOf) {
		const all = node.anyOf.flatMap((n) => enumOf(n) ?? []);
		return all.length ? all : null;
	}
	return null;
}

/** Form fields for a strategy's parameter schema (a Pydantic model's JSON Schema). */
export function fieldsOf(schema: Record<string, unknown>): Field[] {
	const properties = (schema.properties ?? {}) as Record<string, SchemaNode>;
	const required = new Set((schema.required ?? []) as string[]);
	const defs = (schema.$defs ?? {}) as Record<string, SchemaNode>;
	const fields: Field[] = [];
	for (const [name, raw] of Object.entries(properties)) {
		let node = resolve(raw, defs);
		let nullable = false;
		if (node.anyOf) {
			const others = node.anyOf.filter((n) => n.type !== 'null');
			nullable = others.length < node.anyOf.length;
			if (others.length === 1) node = { ...node, ...resolve(others[0], defs), anyOf: undefined };
		}
		const choices = enumOf(node);
		let kind: FieldKind;
		let options: string[] = [];
		if (node.type === 'boolean') kind = 'boolean';
		else if (node.type === 'integer') kind = 'integer';
		else if (node.type === 'number') kind = 'number';
		else if (node.type === 'string' && node.format === 'date') kind = 'date';
		else if (choices && node.type !== 'array') {
			kind = 'choice';
			options = choices;
		} else if (node.type === 'array') {
			const items = node.items ? resolve(node.items, defs) : undefined;
			const itemChoices = enumOf(items);
			if (itemChoices) {
				kind = 'choices';
				options = itemChoices;
			} else kind = 'list';
		} else kind = 'text';
		fields.push({
			name,
			label: labelOf(name),
			help: raw.description ?? node.description ?? '',
			kind,
			required: required.has(name),
			nullable,
			options,
			min: node.minimum ?? node.exclusiveMinimum,
			max: node.maximum ?? node.exclusiveMaximum,
			default: raw.default ?? node.default,
			common: COMMON.includes(name)
		});
	}
	const rank = (f: Field) => (f.common ? COMMON.indexOf(f.name) : -1);
	return fields.sort((a, b) => Number(a.common) - Number(b.common) || rank(a) - rank(b));
}

/** A field's value as the form holds it: text for inputs, a list for choices. */
export type FormValue = string | boolean | string[];

export function initial(field: Field, given: string[] | undefined): FormValue {
	if (field.kind === 'boolean') {
		if (given?.length) return given[0] === 'true';
		return field.default === true;
	}
	if (field.kind === 'choices') {
		if (given?.length)
			return given.flatMap((g) => g.split(',')).filter((g) => field.options.includes(g));
		return Array.isArray(field.default) ? field.default.map(text) : [];
	}
	if (given?.length) return field.kind === 'list' ? given.join(',') : given[0];
	if (field.default === null || field.default === undefined) return '';
	return Array.isArray(field.default) ? field.default.map(text).join(',') : text(field.default);
}

/** The request's parameters: values as the schema wants them, empty optional ones left out. */
export function paramsOf(
	fields: Field[],
	values: Record<string, FormValue>
): Record<string, unknown> {
	const out: Record<string, unknown> = {};
	for (const f of fields) {
		const v = values[f.name];
		if (f.kind === 'boolean') out[f.name] = v === true;
		else if (f.kind === 'choices') out[f.name] = v;
		else if (typeof v === 'string') {
			const text = v.trim();
			if (text === '') {
				if (f.nullable) out[f.name] = null;
				else if (f.kind === 'list') out[f.name] = [];
				continue;
			}
			if (f.kind === 'number' || f.kind === 'integer') out[f.name] = Number(text);
			else if (f.kind === 'list')
				out[f.name] = text
					.split(/[,\s]+/)
					.map((s) => s.trim())
					.filter(Boolean);
			else out[f.name] = text;
		}
	}
	return out;
}
