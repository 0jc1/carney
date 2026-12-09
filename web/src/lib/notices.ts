/** Form 144 notices of proposed sales: filters and labels shared by the company, insider, feed
 * and screener pages. */
import type { Notice, NoticeQuery } from '#lib/api/types.js';

/** What a reader filters notices by; the scope (company, seller) is fixed by the page. */
export type NoticeFilters = Omit<
	NoticeQuery,
	'issuer' | 'seller' | 'sort' | 'order' | 'offset' | 'limit'
>;
type NoticeFilterKey = keyof NoticeFilters;

const NOTICE_FILTER_KEYS: NoticeFilterKey[] = [
	'status',
	'min_value',
	'min_age_days',
	'since',
	'until'
];

/** Notice filters from an address's query (the feed's Form 144 tab). */
export function noticeFiltersFromParams(params: Pick<URLSearchParams, 'get'>): NoticeFilters {
	const out: Record<string, unknown> = {};
	for (const key of NOTICE_FILTER_KEYS) {
		const value = params.get(key);
		if (value === null || value === '') continue;
		if (key === 'min_value' || key === 'min_age_days') out[key] = Number(value);
		else out[key] = value;
	}
	return out;
}

/** Notice filters as address query pairs. */
export function noticeFiltersToParams(filters: NoticeFilters, params: URLSearchParams): void {
	for (const key of NOTICE_FILTER_KEYS) {
		const value = filters[key];
		if (value === undefined || value === null || value === '') continue;
		params.set(key, String(value));
	}
}

export const STATUS: Record<Notice['status'], { label: string; title: string; cls: string }> = {
	matched: {
		label: 'Sold',
		title: 'Form 4 sales by the seller cover the notice',
		cls: 'bg-sell/15 text-sell'
	},
	partial: {
		label: 'Partly sold',
		title: 'Form 4 sales by the seller cover part of the notice so far',
		cls: 'bg-sell/10 text-sell'
	},
	open: {
		label: 'No Form 4 yet',
		title: 'No matching Form 4 sale yet; the seller has until the end of the window',
		cls: 'bg-estimate/15 text-estimate'
	},
	expired: {
		label: 'No sale',
		title: 'No matching Form 4 sale in the three months after the notice',
		cls: 'bg-muted text-muted-foreground'
	}
};

export function sellerName(n: Pick<Notice, 'seller' | 'seller_name'>): string {
	return n.seller_name ?? n.seller?.name ?? 'Unknown seller';
}
