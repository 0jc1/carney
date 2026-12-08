import type { Roles, TradeType } from '#lib/api/types.js';

const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' });
const compactUsd = new Intl.NumberFormat('en-US', {
	style: 'currency',
	currency: 'USD',
	notation: 'compact',
	maximumFractionDigits: 1
});
const count = new Intl.NumberFormat('en-US', { maximumFractionDigits: 4 });

/** $1.2M, $45K, $950: compact, for tables. */
export function money(value: number | null | undefined): string {
	if (value === null || value === undefined) return '—';
	return Math.abs(value) < 1000 ? usd.format(value) : compactUsd.format(value);
}

/** $1,234,567.89: exact, for tooltips. */
export function moneyExact(value: number | null | undefined): string {
	return value === null || value === undefined ? '' : usd.format(value);
}

/**
 * A reported amount range, never one number (CG-3): "$1K–$15K", "over $50M" (no upper bound:
 * the report says "Over $50,000,000", stored as 50,000,001 and up), "$2,500" (exact).
 */
export function range(low: number | null | undefined, high: number | null | undefined): string {
	if (low === null || low === undefined) return '—';
	if (high === null || high === undefined) return `over ${money(low - 1)}`;
	if (high === low) return money(low);
	return `${money(low)}–${money(high)}`;
}

/** The exact range, for tooltips. */
export function rangeExact(
	low: number | null | undefined,
	high: number | null | undefined
): string {
	if (low === null || low === undefined) return '';
	if (high === null || high === undefined) return `Over ${moneyExact(low - 1)}`;
	return high === low ? moneyExact(low) : `${moneyExact(low)} – ${moneyExact(high)}`;
}

export function price(value: number | null | undefined): string {
	if (value === null || value === undefined) return '—';
	const digits = value !== 0 && Math.abs(value) < 1 ? 4 : 2;
	return (
		'$' + value.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: digits })
	);
}

const pct = new Intl.NumberFormat('en-US', {
	style: 'percent',
	minimumFractionDigits: 1,
	maximumFractionDigits: 1
});

/** A fraction as a percentage with its sign: +4.2%, −1.0% (a true minus sign). */
export function signedPercent(value: number | null | undefined): string {
	if (value === null || value === undefined) return '—';
	const text = pct.format(Math.abs(value));
	if (text === '0.0%') return text;
	return (value < 0 ? '\u2212' : '+') + text;
}

/** A fraction as a percentage without a sign: 4.2%. */
export function percent(value: number | null | undefined): string {
	return value === null || value === undefined ? '—' : pct.format(value);
}

/** A share (0 to 1) as a whole percentage. */
export function share(value: number | null | undefined): string {
	return value === null || value === undefined ? '—' : `${Math.round(value * 100)}%`;
}

export function shares(value: number | null | undefined): string {
	return value === null || value === undefined ? '—' : count.format(value);
}

export function integer(value: number | null | undefined): string {
	return value === null || value === undefined ? '—' : count.format(Math.round(value));
}

/** Dates are shown as YYYY-MM-DD: unambiguous and they line up in tables. */
export function day(value: string | null | undefined): string {
	return value ? value.slice(0, 10) : '—';
}

export function dateTime(value: string | null | undefined): string {
	if (!value) return '—';
	// dateStyle/timeStyle cannot be combined with timeZoneName, so spell the fields out.
	return new Date(value).toLocaleString('en-US', {
		year: 'numeric',
		month: 'short',
		day: 'numeric',
		hour: 'numeric',
		minute: '2-digit',
		timeZone: 'America/New_York',
		timeZoneName: 'short'
	});
}

export function ago(value: string | null | undefined, now: number = Date.now()): string {
	if (!value) return 'never';
	const seconds = Math.max(0, Math.round((now - new Date(value).getTime()) / 1000));
	if (seconds < 60) return `${seconds} s ago`;
	const minutes = Math.round(seconds / 60);
	if (minutes < 60) return `${minutes} min ago`;
	const hours = Math.round(minutes / 60);
	if (hours < 48) return `${hours} h ago`;
	return `${Math.round(hours / 24)} days ago`;
}

export function duration(from: string | null | undefined, to: string | null | undefined): string {
	if (!from) return '—';
	const seconds = Math.round(
		((to ? new Date(to).getTime() : Date.now()) - new Date(from).getTime()) / 1000
	);
	if (seconds < 60) return `${seconds} s`;
	if (seconds < 3600) return `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
	return `${Math.floor(seconds / 3600)} h ${Math.floor((seconds % 3600) / 60)} min`;
}

export const TRADE_TYPES: { value: TradeType; label: string }[] = [
	{ value: 'open_market_buy', label: 'Buy' },
	{ value: 'open_market_sell', label: 'Sell' },
	{ value: 'grant_award', label: 'Grant' },
	{ value: 'option_exercise', label: 'Exercise' },
	{ value: 'tax_withholding', label: 'Tax' },
	{ value: 'gift', label: 'Gift' },
	{ value: 'conversion', label: 'Conversion' },
	{ value: 'other', label: 'Other' }
];

export function tradeLabel(type: TradeType | null | undefined): string {
	if (!type) return 'Holding';
	return TRADE_TYPES.find((t) => t.value === type)?.label ?? type;
}

/** "Director, CEO, 10% owner" */
export function roleText(roles: Roles, { short = false } = {}): string {
	const parts: string[] = [];
	if (roles.is_director) parts.push('Director');
	if (roles.is_officer) parts.push(roles.officer_title || 'Officer');
	if (roles.is_ten_percent_owner) parts.push(short ? '10%' : '10% owner');
	if (roles.is_other) parts.push(roles.other_text || 'Other');
	return parts.join(', ') || '—';
}

export const FLAG_LABELS: Record<string, string> = {
	price_equals_shares: 'Price equals the share count (likely a filing error)',
	price_implausible: 'Price above $1M a share',
	value_implausible: 'Value above $50B',
	share_math: 'Shares owned after the trade don’t follow from the row before',
	off_market: 'Price more than 15% outside the day’s trading range'
};

/** Data-quality flags on 13F filings (13F-2, 13F-3, NF-R3). */
export const FORM13F_FLAG_LABELS: Record<string, string> = {
	total_mismatch: 'Holdings don’t add up to the cover page’s total value',
	count_mismatch: 'Number of holdings differs from the cover page’s count',
	missing_table: 'Cover page lists holdings, but no holdings table was filed',
	amendment_type_guessed: 'Amendment type missing or contradicted by its rows, so guessed',
	partial_restatement: 'Restatement much smaller than the report it replaces',
	orphan_amendment: 'Amendment whose original report isn’t loaded',
	empty_restatement: 'Restatement without holdings: amends the cover page only',
	refiled: 'Report filed again as a new 13F-HR, replacing the earlier one',
	units: 'Values about 1000 times off other filers’ for the same securities: corrected'
};

/** Flags that leave a transaction without a value: its price can't be trusted. The others are
 * warnings shown beside the value. */
export const PRICE_FLAGS: ReadonlySet<string> = new Set([
	'price_equals_shares',
	'price_implausible',
	'value_implausible'
]);

/** Suspicious price bars (PX-3). */
export const PRICE_FLAG_LABELS: Record<string, string> = {
	nonpositive: 'Price of zero or less',
	inconsistent: 'Close outside the day’s high and low',
	jump: 'Move larger than the jump threshold',
	gap: 'More than six days after the previous bar'
};

/** A quarter end (period of report) as "Q2 2026". */
export function quarterLabel(value: string | null | undefined): string {
	if (!value) return '—';
	const month = Number(value.slice(5, 7));
	return `Q${Math.ceil(month / 3)} ${value.slice(0, 4)}`;
}

/** Quarter-over-quarter changes of a 13F position (13F-5). */
export const CHANGE_LABELS: Record<string, { label: string; title: string }> = {
	new: { label: 'New', title: 'Not held the quarter before' },
	added: { label: 'Added', title: 'More shares than the quarter before (after splits)' },
	reduced: { label: 'Reduced', title: 'Fewer shares than the quarter before (after splits)' },
	unchanged: { label: 'Unchanged', title: 'Within 0.1% of the quarter before (after splits)' },
	sold_out: { label: 'Sold out', title: 'Held the quarter before, not now' },
	first_report: {
		label: 'First report',
		title: 'No holdings report for the quarter before, so no change is known'
	}
};

/** 13F row kinds: shares, principal amounts (bonds) and options. */
export const KIND_LABELS: Record<string, string> = {
	SH: 'Shares',
	PRN: 'Principal',
	CALL: 'Call',
	PUT: 'Put'
};

/** Flags on a security's quarter (splits). */
export const SPLIT_FLAG_LABELS: Record<string, string> = {
	split_unconfirmed: 'A split in the price data that holders’ shares don’t show: not applied',
	split_inferred: 'A split inferred from holders’ shares (not in the price data)'
};

/** A ratio such as Sharpe or beta, to two decimals. */
export function ratioText(value: number | null | undefined): string {
	return value === null || value === undefined ? '—' : value.toFixed(2);
}
