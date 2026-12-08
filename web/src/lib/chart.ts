import type { ChartBar, ChartEvent, TradeDay } from '#lib/api/types.js';

/** Insider trades marked on the price chart, grouped by the day they are plotted at. */
export interface ChartDay {
	/** Trading day the marker sits on (the trade's day, or the next trading day). */
	date: string;
	side: 'buy' | 'sell';
	trades: number;
	planned: number;
	value: number;
	insiders: string[];
}

export type PlotBy = 'txn_date' | 'public_date';
export type ChartRange = '3M' | '1Y' | '3Y' | 'All';

export const RANGES: { value: ChartRange; label: string; months: number | null }[] = [
	{ value: '3M', label: '3M', months: 3 },
	{ value: '1Y', label: '1Y', months: 12 },
	{ value: '3Y', label: '3Y', months: 36 },
	{ value: 'All', label: 'All', months: null }
];

/** The first bar on or after ``date``, by binary search over ascending ``dates``. */
export function snapToBar(dates: string[], date: string): string | null {
	let lo = 0;
	let hi = dates.length;
	while (lo < hi) {
		const mid = (lo + hi) >> 1;
		if (dates[mid] < date) lo = mid + 1;
		else hi = mid;
	}
	return lo < dates.length ? dates[lo] : null;
}

/** Trades grouped by the trading day they are plotted at and side. Trades after the last bar are
 * left out (the chart can't show them yet). */
export function chartDays(
	bars: ChartBar[],
	trades: TradeDay[],
	{ plotBy, includePlanned }: { plotBy: PlotBy; includePlanned: boolean }
): ChartDay[] {
	const dates = bars.map((b) => b.date);
	const days = new Map<string, ChartDay>();
	for (const t of trades) {
		const trades = includePlanned ? t.trades : t.trades - t.planned;
		if (trades <= 0) continue;
		const date = snapToBar(dates, t[plotBy]);
		if (date === null) continue;
		const key = `${date}|${t.side}`;
		let day = days.get(key);
		if (!day) {
			day = { date, side: t.side, trades: 0, planned: 0, value: 0, insiders: [] };
			days.set(key, day);
		}
		// Values are only known per group: leave planned trades' value out by proportion.
		const share = trades / t.trades;
		day.trades += trades;
		day.planned += includePlanned ? t.planned : 0;
		day.value += t.value * share;
		for (const name of t.insiders) if (!day.insiders.includes(name)) day.insiders.push(name);
	}
	return [...days.values()].sort((a, b) =>
		a.date === b.date ? a.side.localeCompare(b.side) : a.date < b.date ? -1 : 1
	);
}

/** Other disclosures (Congress trades) with the trading day they are plotted at: their date or
 * their public date, snapped to the next bar. Those after the last bar are left out. */
export function chartEvents(
	bars: ChartBar[],
	events: ChartEvent[],
	plotBy: PlotBy
): (ChartEvent & { at: string })[] {
	const dates = bars.map((b) => b.date);
	const out: (ChartEvent & { at: string })[] = [];
	for (const e of events) {
		const at = snapToBar(dates, plotBy === 'txn_date' ? e.date : e.public_date);
		if (at !== null) out.push({ ...e, at });
	}
	return out;
}

/** First day of a range ending at ``last`` (YYYY-MM-DD). */
export function rangeStart(last: string, months: number | null, first: string): string {
	if (months === null) return first;
	const d = new Date(`${last}T00:00:00Z`);
	d.setUTCMonth(d.getUTCMonth() - months);
	const start = d.toISOString().slice(0, 10);
	return start < first ? first : start;
}

/** A theme colour (any CSS syntax, e.g. oklch) as rgba(), which the chart library understands. */
export function cssColor(variable: string, fallback: string): string {
	const value = getComputedStyle(document.documentElement).getPropertyValue(variable).trim();
	const canvas = document.createElement('canvas');
	canvas.width = canvas.height = 1;
	const ctx = canvas.getContext('2d', { willReadFrequently: true });
	if (!ctx || !value) return fallback;
	ctx.fillStyle = fallback;
	ctx.fillStyle = value;
	ctx.fillRect(0, 0, 1, 1);
	const [r, g, b, a] = ctx.getImageData(0, 0, 1, 1).data;
	return `rgba(${r}, ${g}, ${b}, ${(a / 255).toFixed(3)})`;
}

/** The shortest range that still shows the latest trade (1Y when there are none). */
export function defaultRange(bars: ChartBar[], trades: TradeDay[]): ChartRange {
	if (!bars.length || !trades.length) return '1Y';
	const first = bars[0].date;
	const last = bars[bars.length - 1].date;
	const latest = trades.reduce((max, t) => (t.txn_date > max ? t.txn_date : max), '');
	for (const r of RANGES) if (rangeStart(last, r.months, first) <= latest) return r.value;
	return 'All';
}
