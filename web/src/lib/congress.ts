/** Labels for Congress trade reports, shared by the report, member and status pages. */
import type { CongressTradeQuery, PoliticianRef } from '#lib/api/types.js';

/** What a reader filters Congress trades by; the scope (member, company) is fixed by the page. */
export type TradeFilters = Omit<
	CongressTradeQuery,
	'member' | 'issuer' | 'sort' | 'order' | 'offset' | 'limit'
>;
type TradeFilterKey = keyof TradeFilters;

const TRADE_FILTER_KEYS: TradeFilterKey[] = [
	'chamber',
	'txn_type',
	'owner',
	'asset_class',
	'late',
	'min_amount',
	'since',
	'until'
];

/** Trade filters from an address's query (the feed's Congress tab). */
export function tradeFiltersFromParams(params: Pick<URLSearchParams, 'get'>): TradeFilters {
	const out: Record<string, unknown> = {};
	for (const key of TRADE_FILTER_KEYS) {
		const value = params.get(key);
		if (value === null || value === '') continue;
		if (key === 'late') out[key] = value === 'true';
		else if (key === 'min_amount') out[key] = Number(value);
		else out[key] = value;
	}
	return out;
}

/** Trade filters as address query pairs. */
export function tradeFiltersToParams(filters: TradeFilters, params: URLSearchParams): void {
	for (const key of TRADE_FILTER_KEYS) {
		const value = filters[key];
		if (value === undefined || value === null || value === false || value === '') continue;
		params.set(key, String(value));
	}
}

export const OWNERS: Record<string, string> = {
	self: 'Self',
	spouse: 'Spouse',
	joint: 'Joint',
	dependent: 'Child'
};

export const TXN_TYPES: Record<string, string> = {
	purchase: 'Purchase',
	sale: 'Sale',
	partial_sale: 'Partial sale',
	exchange: 'Exchange'
};

export const ASSET_CLASSES: Record<string, string> = {
	stock: 'Stock',
	etf: 'ETF',
	option: 'Option',
	fund: 'Fund',
	bond: 'Bond',
	government: 'Government',
	crypto: 'Crypto',
	other: 'Other'
};

const PARTIES: Record<string, string> = {
	Democrat: 'D',
	Republican: 'R',
	Independent: 'I'
};

/** "D-CA-31", "R-TX" (a senator), or what is known of it. */
export function seat(p: Pick<PoliticianRef, 'party' | 'state' | 'district' | 'chamber'>): string {
	const party = p.party ? (PARTIES[p.party] ?? p.party.slice(0, 1)) : null;
	const place =
		p.state && p.chamber === 'house' && p.district !== null
			? `${p.state}-${p.district === 0 ? 'AL' : p.district}`
			: p.state;
	return [party, place].filter(Boolean).join('-');
}

export function chamberLabel(chamber: string | null | undefined): string {
	return chamber === 'senate' ? 'Senator' : chamber === 'house' ? 'Representative' : 'Filer';
}

/** The member page's address: the Bioguide ID when known. */
export function memberHref(p: Pick<PoliticianRef, 'id' | 'bioguide_id'>): string {
	return `/member/${p.bioguide_id ?? p.id}`;
}
