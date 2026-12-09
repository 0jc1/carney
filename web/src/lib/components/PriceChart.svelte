<script lang="ts">
	/** Daily prices, adjusted for splits, with the company's open-market insider trades and
	 * members' Congress trades marked on them (UI-2). Buys sit below the line, sells above, so
	 * position carries the side as well as colour; insiders are arrows, Congress squares, 5%
	 * holders' 13D and 13G filings circles. */
	import { untrack } from 'svelte';
	import {
		ColorType,
		CrosshairMode,
		LineSeries,
		createChart,
		createSeriesMarkers,
		type IChartApi,
		type ISeriesApi,
		type ISeriesMarkersPluginApi,
		type MouseEventParams,
		type SeriesMarker,
		type Time
	} from 'lightweight-charts';
	import { api, unwrap } from '#lib/api/client.js';
	import type { IssuerChart } from '#lib/api/types.js';
	import {
		RANGES,
		chartDays,
		chartEvents,
		defaultRange,
		cssColor,
		rangeStart,
		type ChartDay,
		type ChartRange,
		type PlotBy
	} from '#lib/chart.js';
	import { download, toCsv } from '#lib/csv.js';
	import { day, integer, money, price, range as amountRange } from '#lib/format.js';
	import { STATUS as NOTICE_STATUS } from '#lib/notices.js';

	let { cik }: { cik: string } = $props();

	let data = $state<IssuerChart | null>(null);
	let ticker = $state<string | null>(null);
	let loading = $state(true);
	let error = $state('');
	let range = $state<ChartRange>('1Y');
	/** Once the reader picks a range, it stays across share classes. */
	let rangePicked = false;
	let plotBy = $state<PlotBy>('txn_date');
	let includePlanned = $state(true);
	let showCongress = $state(true);
	let showStakes = $state(true);
	let showNotices = $state(true);
	let container = $state<HTMLDivElement>();
	let hover = $state<{ date: string; close: number | null; x: number } | null>(null);
	let width = $state(0);
	/** Bumped when a chart is created, so the marker and range effects run against it. */
	let ready = $state(0);

	let chart: IChartApi | null = null;
	let series: ISeriesApi<'Line'> | null = null;
	let markers: ISeriesMarkersPluginApi<Time> | null = null;
	let colors = { buy: '', sell: '', split: '', notice: '' };
	let request = 0;

	async function load(c: string, t: string | null) {
		const mine = ++request;
		loading = true;
		error = '';
		try {
			const result = unwrap(
				await api.GET('/api/issuers/{cik}/chart', {
					params: { path: { cik: c }, query: t ? { ticker: t } : {} }
				})
			);
			if (mine !== request) return;
			data = result;
			if (!rangePicked) range = defaultRange(result.bars, result.trades);
		} catch (e) {
			if (mine === request) error = e instanceof Error ? e.message : String(e);
		} finally {
			if (mine === request) loading = false;
		}
	}

	$effect(() => {
		void load(cik, ticker);
	});

	const bars = $derived(data?.bars ?? []);
	const days = $derived(data ? chartDays(data.bars, data.trades, { plotBy, includePlanned }) : []);
	const daysByDate = $derived.by(() => {
		const found: Record<string, ChartDay[]> = {};
		for (const d of days) (found[d.date] ??= []).push(d);
		return found;
	});
	const events = $derived(
		data
			? chartEvents(
					data.bars,
					data.events.filter((e) =>
						e.kind === 'stake' ? showStakes : e.kind === 'notice' ? showNotices : showCongress
					),
					plotBy
				)
			: []
	);
	const eventsByDate = $derived.by(() => {
		const found: Record<string, typeof events> = {};
		for (const e of events) (found[e.at] ??= []).push(e);
		return found;
	});
	const congressCount = $derived(data?.events.filter((e) => e.kind === 'congress').length ?? 0);
	const stakeCount = $derived(data?.events.filter((e) => e.kind === 'stake').length ?? 0);
	const noticeCount = $derived(data?.events.filter((e) => e.kind === 'notice').length ?? 0);

	function pct(value: number | null | undefined): string {
		return value === null || value === undefined ? '—' : `${+value.toFixed(2)}%`;
	}
	const closes = $derived(new Map(bars.map((b) => [b.date, b.close])));
	const withPrices = $derived(data?.securities.filter((s) => s.status === 'ok') ?? []);
	const shownTrades = $derived(days.reduce((n, d) => n + d.trades, 0));

	function timeText(time: Time): string {
		if (typeof time === 'string') return time;
		if (typeof time === 'number') return new Date(time * 1000).toISOString().slice(0, 10);
		const pad = (n: number) => String(n).padStart(2, '0');
		return `${time.year}-${pad(time.month)}-${pad(time.day)}`;
	}

	function onMove(param: MouseEventParams<Time>) {
		if (!param.point || param.time === undefined || !series) {
			hover = null;
			return;
		}
		const date = timeText(param.time);
		hover = { date, close: closes.get(date) ?? null, x: param.point.x };
	}

	// One chart per loaded series.
	$effect(() => {
		const el = container;
		const current = data;
		if (!el || !current || current.bars.length === 0) return;
		const muted = cssColor('--muted-foreground', 'rgb(115, 115, 115)');
		colors = {
			buy: cssColor('--chart-buy', 'rgb(6, 113, 50)'),
			sell: cssColor('--chart-sell', 'rgb(243, 100, 81)'),
			split: muted,
			notice: cssColor('--estimate', 'rgb(180, 120, 0)')
		};
		const c = createChart(el, {
			autoSize: true,
			layout: {
				background: { type: ColorType.Solid, color: 'transparent' },
				textColor: muted,
				fontFamily: getComputedStyle(el).fontFamily,
				fontSize: 12
			},
			grid: {
				vertLines: { visible: false },
				horzLines: { color: cssColor('--border', 'rgb(229, 229, 229)') }
			},
			rightPriceScale: { borderVisible: false },
			timeScale: { borderVisible: false },
			crosshair: { mode: CrosshairMode.Magnet },
			// The mouse wheel scrolls the page; drag to pan, pinch or drag the axis to zoom.
			handleScroll: { mouseWheel: false, pressedMouseMove: true, horzTouchDrag: true },
			handleScale: { mouseWheel: false, pinch: true, axisPressedMouseMove: true }
		});
		const s = c.addSeries(LineSeries, {
			color: cssColor('--foreground', 'rgb(23, 23, 23)'),
			lineWidth: 2,
			priceLineVisible: false,
			crosshairMarkerRadius: 4
		});
		s.setData(current.bars.map((b) => ({ time: b.date, value: b.close })));
		const m = createSeriesMarkers(s, []);
		c.subscribeCrosshairMove(onMove);
		chart = c;
		series = s;
		markers = m;
		untrack(() => (ready += 1));
		return () => {
			c.unsubscribeCrosshairMove(onMove);
			c.remove();
			chart = series = markers = null;
			hover = null;
		};
	});

	// Markers: insider trades, Congress trades, and splits.
	$effect(() => {
		void ready;
		const list = days;
		const others = events;
		const splits = data?.splits ?? [];
		if (!markers) return;
		const first = bars[0]?.date ?? '';
		const dated: { date: string; marker: SeriesMarker<Time> }[] = list.map((d) => ({
			date: d.date,
			marker: {
				time: d.date,
				position: d.side === 'buy' ? 'belowBar' : 'aboveBar',
				shape: d.side === 'buy' ? 'arrowUp' : 'arrowDown',
				color: d.side === 'buy' ? colors.buy : colors.sell,
				size: d.value >= 1_000_000 ? 1.6 : 1.1
			}
		}));
		for (const e of others) {
			if (e.kind === 'notice') {
				dated.push({
					date: e.at,
					marker: {
						time: e.at,
						position: 'aboveBar',
						shape: 'arrowDown',
						color: colors.notice,
						size: 0.8
					}
				});
				continue;
			}
			const buy = e.side === 'buy';
			dated.push({
				date: e.at,
				marker: {
					time: e.at,
					position: buy ? 'belowBar' : 'aboveBar',
					shape: e.kind === 'stake' ? 'circle' : 'square',
					color: buy ? colors.buy : colors.sell,
					size: e.kind === 'stake' ? 1 : 0.9
				}
			});
		}
		for (const split of splits) {
			if (split.date < first) continue;
			const ratio =
				split.ratio >= 1 ? `${+split.ratio.toFixed(3)}:1` : `1:${+(1 / split.ratio).toFixed(3)}`;
			dated.push({
				date: split.date,
				marker: {
					time: split.date,
					position: 'aboveBar',
					shape: 'circle',
					color: colors.split,
					size: 0.8,
					text: `${ratio} split`
				}
			});
		}
		dated.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
		const all = dated.map((d) => d.marker);
		markers.setMarkers(all);
	});

	// The visible range.
	$effect(() => {
		void ready;
		const months = RANGES.find((r) => r.value === range)?.months ?? null;
		if (!chart || bars.length === 0) return;
		const first = bars[0].date;
		const last = bars[bars.length - 1].date;
		chart.timeScale().setVisibleRange({
			from: rangeStart(last, months, first),
			to: last
		});
	});

	function exportCsv() {
		if (!data?.security) return;
		download(
			`carney-${data.security.ticker}-prices-split-adjusted.csv`,
			toCsv(
				['date', 'open', 'high', 'low', 'close', 'volume'],
				bars.map((b) => [b.date, b.open, b.high, b.low, b.close, b.volume])
			)
		);
	}

	function sideText(d: ChartDay): string {
		const verb = d.side === 'buy' ? 'Bought' : 'Sold';
		const planned = d.planned ? `, ${d.planned} under a 10b5-1 plan` : '';
		return `${verb} ${money(d.value)} · ${d.trades} trade${d.trades === 1 ? '' : 's'}${planned}`;
	}

	const control =
		'h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50';
	const segment =
		'px-2.5 py-1 text-xs hover:bg-muted aria-pressed:bg-foreground aria-pressed:text-background';
</script>

<section class="space-y-3" aria-label="Price chart">
	<div class="flex flex-wrap items-center gap-3 text-sm">
		{#if withPrices.length > 1}
			<select
				class={control}
				aria-label="Share class"
				value={data?.security?.ticker ?? ''}
				onchange={(e) => (ticker = e.currentTarget.value)}
			>
				{#each withPrices as s (s.ticker)}
					<option value={s.ticker}>{s.ticker}</option>
				{/each}
			</select>
		{/if}
		<div class="flex overflow-hidden rounded-md border" role="group" aria-label="Range">
			{#each RANGES as r (r.value)}
				<button
					type="button"
					class={segment}
					aria-pressed={range === r.value}
					onclick={() => {
						range = r.value;
						rangePicked = true;
					}}
				>
					{r.label}
				</button>
			{/each}
		</div>
		<label class="flex items-center gap-1.5">
			<span class="text-xs text-muted-foreground">Mark trades at</span>
			<select
				class={control}
				value={plotBy}
				onchange={(e) => (plotBy = e.currentTarget.value as PlotBy)}
			>
				<option value="txn_date">the trade date</option>
				<option value="public_date">the disclosure date</option>
			</select>
		</label>
		<label class="flex items-center gap-1.5">
			<input type="checkbox" bind:checked={includePlanned} />
			Include 10b5-1 plan trades
		</label>
		{#if congressCount}
			<label class="flex items-center gap-1.5">
				<input type="checkbox" bind:checked={showCongress} />
				Congress trades
			</label>
		{/if}
		{#if stakeCount}
			<label class="flex items-center gap-1.5">
				<input type="checkbox" bind:checked={showStakes} />
				5% holders
			</label>
		{/if}
		{#if noticeCount}
			<label class="flex items-center gap-1.5">
				<input type="checkbox" bind:checked={showNotices} />
				Form 144 notices
			</label>
		{/if}
		{#if bars.length}
			<button type="button" class="ml-auto text-xs underline" onclick={exportCsv}>
				Prices CSV
			</button>
		{/if}
	</div>

	{#if error}
		<p class="text-sm text-destructive" role="alert">Could not load prices: {error}</p>
	{:else if data && bars.length === 0 && !loading}
		{@const s = data.security}
		<p class="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
			{#if !s}
				No ticker is known for this company, so there are no prices.
			{:else if s.status === null}
				Prices for {s.ticker} have not been fetched yet. They are fetched every weekday evening, or now
				with “Update prices” on the <a href="/status" class="underline">Status</a> page.
			{:else if s.status === 'no_data'}
				No price provider has a history for {s.ticker}: common for companies no longer listed.
				Backtests leave its trades out and say so.
			{:else}
				Fetching prices for {s.ticker} failed; it is tried again on the next run.
			{/if}
		</p>
	{/if}

	{#if data?.security?.mismatch}
		<p class="rounded-md border border-estimate/40 bg-estimate/10 px-3 py-2 text-sm" role="note">
			⚠ These prices may belong to another security: {integer(data.security.trades_off)} of
			{integer(data.security.trades_checked)} open-market prices in the filings fall outside the day’s
			trading range.
		</p>
	{/if}

	{#if bars.length}
		<div
			class="relative h-80 transition-opacity {loading ? 'opacity-60' : ''}"
			bind:clientWidth={width}
		>
			<div bind:this={container} class="h-full w-full"></div>
			{#if hover}
				{@const found = daysByDate[hover.date] ?? []}
				{@const other = eventsByDate[hover.date] ?? []}
				<div
					class="pointer-events-none absolute top-2 z-10 w-64 rounded-md border bg-popover p-2 text-xs shadow-sm"
					style:left="{hover.x > width - 280 ? hover.x - 272 : hover.x + 16}px"
				>
					<p class="tabular">
						<span class="text-sm font-semibold text-foreground">{price(hover.close)}</span>
						<span class="text-muted-foreground">close {day(hover.date)}</span>
					</p>
					{#each found as d (d.side)}
						<div class="mt-1.5 flex gap-2">
							<span
								class="mt-1.5 h-0.5 w-3 shrink-0 {d.side === 'buy'
									? 'bg-chart-buy'
									: 'bg-chart-sell'}"
							></span>
							<div>
								<p class="font-medium text-foreground">{sideText(d)}</p>
								<p class="text-muted-foreground">
									{d.insiders.slice(0, 3).join(', ')}{d.insiders.length > 3
										? ` +${d.insiders.length - 3}`
										: ''}
								</p>
							</div>
						</div>
					{/each}
					{#each other.slice(0, 4) as e, i (i)}
						<div class="mt-1.5 flex gap-2">
							<span
								class="mt-1 size-2 shrink-0 {e.kind === 'notice'
									? 'bg-estimate'
									: e.side === 'buy'
										? 'bg-chart-buy'
										: 'bg-chart-sell'}"
							></span>
							{#if e.kind === 'notice'}
								<div>
									<p class="font-medium text-foreground">
										{e.who} proposes to sell {money(e.value)}
									</p>
									<p class="text-muted-foreground">
										Form 144 · sale {day(e.date)}, filed {day(e.public_date)}
										{#if e.status}· {NOTICE_STATUS[e.status as keyof typeof NOTICE_STATUS]?.label ??
												e.status}{/if}
									</p>
								</div>
							{:else if e.kind === 'stake'}
								<div>
									<p class="font-medium text-foreground">
										{e.who}: {pct(e.percent)}
										{#if e.prev_percent !== null && e.prev_percent !== undefined}
											<span class="font-normal text-muted-foreground">
												(was {pct(e.prev_percent)})
											</span>
										{/if}
									</p>
									<p class="text-muted-foreground">
										Schedule {e.schedule} · event {day(e.date)}, filed {day(e.public_date)}
									</p>
								</div>
							{:else}
								<div>
									<p class="font-medium text-foreground">
										{e.who}
										{e.side === 'buy' ? 'bought' : 'sold'}
										{amountRange(e.amount_low ?? 0, e.amount_high ?? null)}
									</p>
									<p class="text-muted-foreground">
										Congress · traded {day(e.date)}, reported {day(e.public_date)}
									</p>
								</div>
							{/if}
						</div>
					{/each}
					{#if other.length > 4}
						<p class="mt-1 text-muted-foreground">+{other.length - 4} more disclosures</p>
					{/if}
				</div>
			{/if}
		</div>
		<div class="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
			<span class="flex items-center gap-1">
				<svg width="10" height="10" viewBox="0 0 10 10" class="text-chart-buy" aria-hidden="true">
					<path d="M5 1 L9 9 L1 9 Z" fill="currentColor" />
				</svg>
				Open-market buy
			</span>
			<span class="flex items-center gap-1">
				<svg width="10" height="10" viewBox="0 0 10 10" class="text-chart-sell" aria-hidden="true">
					<path d="M1 1 L9 1 L5 9 Z" fill="currentColor" />
				</svg>
				Open-market sell
			</span>
			{#if congressCount}
				<span class="flex items-center gap-1">
					<svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
						<rect x="1" y="1" width="8" height="8" class="fill-chart-buy" />
					</svg>
					<svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
						<rect x="1" y="1" width="8" height="8" class="fill-chart-sell" />
					</svg>
					Congress purchase / sale
				</span>
			{/if}
			{#if stakeCount}
				<span class="flex items-center gap-1">
					<svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
						<circle cx="5" cy="5" r="4" class="fill-chart-buy" />
					</svg>
					<svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
						<circle cx="5" cy="5" r="4" class="fill-chart-sell" />
					</svg>
					5% holder: new or larger stake / smaller
				</span>
			{/if}
			{#if noticeCount}
				<span class="flex items-center gap-1">
					<svg width="10" height="10" viewBox="0 0 10 10" class="text-estimate" aria-hidden="true">
						<path d="M1 1 L9 1 L5 9 Z" fill="currentColor" />
					</svg>
					Form 144: proposed sale
				</span>
			{/if}
			<span>
				{integer(shownTrades)} insider trade{shownTrades === 1 ? '' : 's'} marked, larger markers for
				days of $1M or more.
			</span>
			<span class="w-full">
				{data?.security?.ticker} closing prices adjusted for splits, from {data?.security
					?.provider ?? '—'}. Drag to pan; the table below lists every trade.
			</span>
		</div>
	{/if}
</section>
