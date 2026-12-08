<script lang="ts">
	/** Returns after the feed's filtered events (AN-5): one filing's matching trades of one type in
	 * one company is an event, entered at the first open after the filing was public. */
	import { api, unwrap } from '#lib/api/client.js';
	import type {
		EventReturns,
		EventSummary,
		FeedQuery,
		ReturnStats,
		TradeType
	} from '#lib/api/types.js';
	import Disclaimer from '#lib/components/Disclaimer.svelte';
	import { paramsFromQuery } from '#lib/feed.js';
	import { integer, percent, share, signedPercent, tradeLabel } from '#lib/format.js';

	let { query }: { query: FeedQuery } = $props();

	let open = $state(false);
	let data = $state<EventReturns | null>(null);
	let error = $state('');
	let loading = $state(false);
	let benchmark = $state<string | null>(null);
	let measure = $state<'excess' | 'ret'>('excess');
	let request = 0;

	/** The filters the endpoint takes (not the feed's order). */
	const filters = $derived({ ...query, sort: undefined, order: undefined });

	$effect(() => {
		if (!open) return;
		const params = { ...filters, ...(benchmark ? { benchmark } : {}) };
		const mine = ++request;
		loading = true;
		error = '';
		api
			.GET('/api/analytics/event-returns', { params: { query: params } })
			.then(unwrap)
			.then((found) => {
				if (mine === request) data = found;
			})
			.catch((e: unknown) => {
				if (mine === request) error = e instanceof Error ? e.message : String(e);
			})
			.finally(() => {
				if (mine === request) loading = false;
			});
	});

	const bench = $derived(data?.benchmark ?? null);
	const shown = $derived(bench ? measure : 'ret');
	const types = $derived([...new Set((data?.summary ?? []).map((s) => s.trade_type))]);

	function rowsFor(type: string | null | undefined): EventSummary[] {
		return (data?.summary ?? []).filter((s) => s.trade_type === type);
	}

	function stats(s: EventSummary): ReturnStats {
		return shown === 'excess' ? s.excess : s.ret;
	}

	/** The new-backtest form for the event-filter template, with these filters. */
	const backtestHref = $derived.by(() => {
		const params = paramsFromQuery(query);
		for (const key of ['sort', 'order', 'holdings', 'issuer_id', 'filer_id', 'since', 'until'])
			params.delete(key);
		params.set('exclude_planned', String(query.exclude_planned ?? false));
		if (query.since) params.set('start', query.since);
		if (query.until) params.set('end', query.until);
		params.set('strategy', 'event_filter');
		return `/backtests/new?${params}`;
	});

	const control =
		'h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50';
	const toggleButton =
		'px-2.5 py-1 text-xs hover:bg-muted aria-pressed:bg-foreground aria-pressed:text-background';
</script>

<section class="space-y-3 rounded-lg border p-3" aria-labelledby="event-returns-heading">
	<div class="flex flex-wrap items-center gap-x-4 gap-y-2">
		<h2 id="event-returns-heading" class="text-base font-semibold">Returns of these events</h2>
		<button
			type="button"
			class="rounded-md border px-3 py-1 text-sm hover:bg-muted"
			aria-expanded={open}
			onclick={() => (open = !open)}
		>
			{open ? 'Hide' : 'Measure'}
		</button>
		{#if open && data}
			{#if bench}
				<div class="flex overflow-hidden rounded-md border" role="group" aria-label="Show">
					<button
						type="button"
						class={toggleButton}
						aria-pressed={measure === 'excess'}
						onclick={() => (measure = 'excess')}
					>
						vs {bench}
					</button>
					<button
						type="button"
						class={toggleButton}
						aria-pressed={measure === 'ret'}
						onclick={() => (measure = 'ret')}
					>
						Return
					</button>
				</div>
			{/if}
			{#if data.benchmarks.length > 1}
				<label class="flex items-center gap-1.5 text-sm">
					<span class="text-xs text-muted-foreground">Benchmark</span>
					<select
						class={control}
						value={benchmark ?? data.benchmarks[0]}
						onchange={(e) => (benchmark = e.currentTarget.value)}
					>
						{#each data.benchmarks as b (b)}
							<option value={b}>{b}</option>
						{/each}
					</select>
				</label>
			{/if}
			<a href={backtestHref} class="text-sm underline">Backtest these events</a>
		{/if}
	</div>

	{#if open}
		{#if error}
			<p class="text-sm text-destructive" role="alert">Could not measure: {error}</p>
		{:else if !data}
			<p class="text-sm text-muted-foreground">Measuring…</p>
		{:else}
			<div class={loading ? 'space-y-3 opacity-60 transition-opacity' : 'space-y-3'}>
				<p class="max-w-3xl text-xs text-muted-foreground">
					Each filing's matching trades of one type in one company are one event, bought at the
					first open after the filing was public (that day's when EDGAR accepted it before 9:30,
					otherwise the next trading day's) and held to the close {data.horizons.join(', ')} trading days
					later, with dividends.
					{#if bench}“vs {bench}” is the difference from {bench} over the same days.{/if}
					{integer(data.events)} events: {integer(data.outcomes.ok + data.outcomes.pending)} priced,
					{integer(data.outcomes.no_prices)} without prices,
					{integer(data.outcomes.unresolved)} in companies without a security{#if data.outcomes.mismatch},
						{integer(data.outcomes.mismatch)} left out because their prices don't match the filings{/if}.
				</p>
				{#if data.capped}
					<p class="text-sm text-estimate" role="status">
						More than {integer(data.max_events)} events match: only the latest {integer(
							data.max_events
						)} are measured. Narrow the dates to measure the rest.
					</p>
				{/if}
				{#if types.length === 0}
					<p class="text-sm text-muted-foreground">No priced events to average.</p>
				{/if}
				<div class="grid grid-cols-1 gap-4 lg:grid-cols-2">
					{#each types as type (type ?? '')}
						{@const rows = rowsFor(type)}
						<div class="overflow-x-auto rounded-lg border">
							<table class="w-full text-sm">
								<caption class="px-3 pt-2 text-left text-sm font-medium">
									After {tradeLabel(type as TradeType | null).toLowerCase()}
									<span class="font-normal text-muted-foreground">
										· {shown === 'excess' ? `against ${bench}` : 'returns'}
									</span>
								</caption>
								<thead>
									<tr class="text-xs text-muted-foreground">
										<th class="px-3 py-1.5 text-left font-normal"></th>
										{#each rows as s (s.days)}
											<th class="px-3 py-1.5 text-right font-normal">{s.days} days</th>
										{/each}
									</tr>
								</thead>
								<tbody class="tabular">
									<tr>
										<th
											class="px-3 py-1 text-left font-normal text-muted-foreground"
											title="Mean return from the entry open to the close that many trading days later"
										>
											Average
										</th>
										{#each rows as s (s.days)}
											<td class="px-3 py-1 text-right font-medium">
												{signedPercent(stats(s).mean)}
											</td>
										{/each}
									</tr>
									<tr>
										<th class="px-3 py-1 text-left font-normal text-muted-foreground">Median</th>
										{#each rows as s (s.days)}
											<td class="px-3 py-1 text-right">{signedPercent(stats(s).median)}</td>
										{/each}
									</tr>
									<tr>
										<th
											class="px-3 py-1 text-left font-normal text-muted-foreground"
											title="Hit rate: share of events with a return above zero (or above the benchmark's)"
										>
											{shown === 'excess' ? `Beat ${bench}` : 'Went up'}
										</th>
										{#each rows as s (s.days)}
											<td class="px-3 py-1 text-right">{share(stats(s).positive)}</td>
										{/each}
									</tr>
									<tr>
										<th
											class="px-3 py-1 text-left font-normal text-muted-foreground"
											title="Standard error of the average: with few events, averages swing widely"
										>
											Std. error
										</th>
										{#each rows as s (s.days)}
											<td class="px-3 py-1 text-right text-muted-foreground">
												{stats(s).stderr === null ? '—' : `±${percent(stats(s).stderr)}`}
											</td>
										{/each}
									</tr>
									<tr>
										<th
											class="px-3 py-1 pb-2 text-left font-normal text-muted-foreground"
											title="Events measured at this horizon; younger ones aren't counted yet, and those whose prices stop first are left out"
										>
											Events
										</th>
										{#each rows as s (s.days)}
											<td
												class="px-3 py-1 pb-2 text-right text-muted-foreground"
												title="{s.pending} not yet {s.days} trading days old, {s.ended} whose prices stop first"
											>
												{integer(stats(s).count)}
											</td>
										{/each}
									</tr>
								</tbody>
							</table>
						</div>
					{/each}
				</div>
				<Disclaimer />
			</div>
		{/if}
	{/if}
</section>
