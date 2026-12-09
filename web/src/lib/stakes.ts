/** 5% holders from Schedules 13D and 13G: filters and labels shared by the company, holder, feed
 * and screener pages. */
import type { Stake, StakeQuery } from '#lib/api/types.js';

/** What a reader filters stakes by; the scope (company, holder) is fixed by the page. */
export type StakeFilters = Omit<
	StakeQuery,
	'issuer' | 'holder' | 'chain' | 'sort' | 'order' | 'offset' | 'limit'
>;
type StakeFilterKey = keyof StakeFilters;

const STAKE_FILTER_KEYS: StakeFilterKey[] = [
	'schedule',
	'kind',
	'latest',
	'min_percent',
	'confidence',
	'since',
	'until'
];

/** Stake filters from an address's query (the feed's 13D/G tab). */
export function stakeFiltersFromParams(params: Pick<URLSearchParams, 'get'>): StakeFilters {
	const out: Record<string, unknown> = {};
	for (const key of STAKE_FILTER_KEYS) {
		const value = params.get(key);
		if (value === null || value === '') continue;
		if (key === 'latest') out[key] = value === 'true';
		else if (key === 'min_percent') out[key] = Number(value);
		else out[key] = value;
	}
	return out;
}

/** Stake filters as address query pairs. */
export function stakeFiltersToParams(filters: StakeFilters, params: URLSearchParams): void {
	for (const key of STAKE_FILTER_KEYS) {
		const value = filters[key];
		if (value === undefined || value === null || value === false || value === '') continue;
		if (key === 'kind' && value === 'all') continue;
		params.set(key, String(value));
	}
}

export const CONFIDENCE: Record<string, string> = {
	high: 'Read from the filing',
	low: 'Partly read from an older text filing: check the original',
	none: 'Not read from this older text filing: see the original'
};

/** "13D", "13G/A no. 3". */
export function scheduleLabel(s: Pick<Stake, 'schedule' | 'form_type' | 'amendment_no'>): string {
	if (!s.form_type.endsWith('/A')) return s.schedule;
	return s.amendment_no ? `${s.schedule}/A no. ${s.amendment_no}` : `${s.schedule}/A`;
}

/** Percent of class, as reported (up to two decimals). */
export function percentText(value: number | null | undefined): string {
	return value === null || value === undefined ? '—' : `${+value.toFixed(2)}%`;
}

/** A holder's first filing about a company. An amendment first in its chain is not: the filings
 * before it were made before coverage starts. */
export function isNew(s: Pick<Stake, 'seq' | 'form_type'>): boolean {
	return s.seq === 1 && !s.form_type.endsWith('/A');
}

/** The change from the holder's previous filing, in percentage points. */
export function changeText(
	s: Pick<Stake, 'percent' | 'prev_percent' | 'seq' | 'form_type'>
): string {
	if (isNew(s)) return 'new';
	if (s.seq === 1) return '—';
	if (s.percent === null || s.prev_percent === null) return '—';
	const d = s.percent - s.prev_percent;
	if (Math.abs(d) < 0.005) return '±0';
	return `${d > 0 ? '+' : '−'}${Math.abs(d).toFixed(2)} pt`;
}

export function holderName(s: Pick<Stake, 'holder' | 'lead_person'>): string {
	return s.holder?.name ?? s.lead_person ?? 'Unknown holder';
}
