<script lang="ts">
	/** Returns after each of an insider's open-market purchases and sales (UI-3). */
	import { api, unwrap } from '#lib/api/client.js';
	import type {
		FilerReturns,
		HorizonReturn,
		ReturnStats,
		ReturnSummary,
		TradeReturns
	} from '#lib/api/types.js';
	import DataTable from '#lib/components/DataTable.svelte';
	import Disclaimer from '#lib/components/Disclaimer.svelte';
	import type { Column } from '#lib/components/data-table.js';
	import { day, money, moneyExact, percent, price, share, signedPercent } from '#lib/format.js';

	let { cik }: { cik: string } = $props();

	let data = $state<FilerReturns | null>(null);
	let error = $state('');
	let benchmark = $state<string | null>(null);
	let includePlanned = $state(false);
	/** Show returns as they are, or against the benchmark. */
	let measure = $state<'excess' | 'ret'>('excess');

	let request = 0;
	$effect(() => {
		const mine = ++request;
		const query = { include_planned: includePlanned, ...(benchmark ? { benchmark } : {}) };
		error = '';
		api
			.GET('/api/filers/{cik}/returns', { params: { path: { cik }, query } })
			.then(unwrap)
			.then((found) => {
				if (mine === request) data = found;
			})
			.catch((e: unknown) => {
				if (mine === request) error = e instanceof Error ? e.message : String(e);
			});
	});

	const events = $derived(data?.events ?? []);
	const bench = $derived(data?.benchmark ?? null);
	const shown = $derived(bench ? measure : 'ret');
	const measured = $derived(events.filter((e) => e.status === 'ok').length);
	const sides = $derived(
		(['buy', 'sell'] as const).filter((side) => events.some((e) => e.side === side))
	);

	function summaryFor(side: 'buy' | 'sell'): ReturnSummary[] {
		return (data?.summary ?? []).filter((s) => s.side === side);
	}

	function stats(s: ReturnSummary): ReturnStats {
		return shown === 'excess' ? s.excess : s.ret;
	}

	function value(h: HorizonReturn | undefined): number | null {
		if (!h) return null;
		return shown === 'excess' ? h.excess : h.ret;
	}

	const STATUS_TEXT: Record<string, string> = {
		pending: 'not yet',
		ended: 'prices end',
		no_prices: '—'
	};

	function horizonTitle(e: TradeReturns, h: HorizonReturn): string {
		if (h.status === 'pending')
			return `Fewer than ${h.days} trading days since ${day(e.entry_date)}`;
		if (h.status === 'ended') return `${e.ticker}'s prices stop before ${h.days} trading days`;
		if (h.status === 'no_prices') return noPricesText(e);
		const parts = [`${day(e.entry_date)} open to ${day(h.exit_date)} close`];
		parts.push(`return ${signedPercent(h.ret)}`);
		if (h.benchmark !== null) parts.push(`${bench} ${signedPercent(h.benchmark)}`);
		return parts.join(' · ');
	}

	function noPricesText(e: TradeReturns): string {
		return e.ticker
			? `No prices for ${e.ticker} around the disclosure`
			: 'No ticker is known for this company';
	}

	const label = $derived(shown === 'excess' ? `vs ${bench}` : 'return');

	const columns: Column<TradeReturns>[] = $derived([
		{
			id: 'public_date',
			label: 'Disclosed',
			value: (e: TradeReturns) => e.public_date,
			cell: disclosedCell
		},
		{
			id: 'company',
			label: 'Company',
			value: (e: TradeReturns) => e.issuer.name,
			cell: companyCell,
			csv: (e: TradeReturns) => `${e.issuer.name}${e.ticker ? ` (${e.ticker})` : ''}`
		},
		{ id: 'side', label: 'Side', value: (e: TradeReturns) => e.side, cell: sideCell },
		{
			id: 'value',
			label: 'Value',
			value: (e: TradeReturns) => e.value,
			cell: valueCell,
			align: 'right'
		},
		{
			id: 'entry',
			label: 'Entry',
			value: (e: TradeReturns) => e.entry_date,
			cell: entryCell,
			csv: (e: TradeReturns) => (e.entry_date ? `${e.entry_date} ${e.entry_price ?? ''}` : ''),
			class: 'hidden md:table-cell'
		},
		...(data?.horizons ?? []).map((days, i): Column<TradeReturns> => ({
			id: `h${days}`,
			label: `${days}d ${label}`,
			value: (e: TradeReturns) => value(e.returns[i]),
			cell: [h0, h1, h2, h3][i],
			align: 'right'
		}))
	]);
</script>

{#snippet disclosedCell(e: TradeReturns)}
	{#if e.url}
		<a href={e.url} target="_blank" rel="noopener noreferrer" class="hover:underline">
			{day(e.public_date)}
		</a>
	{:else}
		{day(e.public_date)}
	{/if}
{/snippet}

{#snippet companyCell(e: TradeReturns)}
	<a href="/company/{e.issuer.cik}" class="hover:underline">{e.issuer.name}</a>
	{#if e.ticker}<span class="ml-1 text-xs text-muted-foreground">{e.ticker}</span>{/if}
	{#if e.mismatch}
		<span
			class="ml-1 text-xs text-muted-foreground"
			title="Most filing prices fall outside {e.ticker}'s daily range: these may be another security's prices. Left out of the averages."
		>
			⚠ prices
		</span>
	{/if}
{/snippet}

{#snippet sideCell(e: TradeReturns)}
	<span
		class="rounded px-1.5 py-0.5 text-xs font-medium {e.side === 'buy'
			? 'bg-buy/15 text-buy'
			: 'bg-sell/15 text-sell'}"
	>
		{e.side === 'buy' ? 'Buy' : 'Sell'}
	</span>
	{#if e.planned}
		<span
			class="ml-1 text-xs text-muted-foreground"
			title="{e.planned} of {e.trades} trades under a Rule 10b5-1 plan"
		>
			10b5-1
		</span>
	{/if}
{/snippet}

{#snippet valueCell(e: TradeReturns)}
	<span title={moneyExact(e.value)}>{money(e.value)}</span>
	<span class="block text-xs text-muted-foreground">
		{e.trades} trade{e.trades === 1 ? '' : 's'}{e.price !== null ? ` · ${price(e.price)}` : ''}
	</span>
{/snippet}

{#snippet entryCell(e: TradeReturns)}
	{#if e.entry_date}
		{day(e.entry_date)}
		<span class="block text-xs text-muted-foreground">open {price(e.entry_price)}</span>
	{:else if e.status === 'pending'}
		<span class="text-muted-foreground">next open</span>
	{:else}
		<span class="text-muted-foreground" title={noPricesText(e)}>—</span>
	{/if}
{/snippet}

<!-- One per horizon (the API's four), since a table cell renders from the row alone. -->
{#snippet h0(e: TradeReturns)}{@render returnCell(e, e.returns[0])}{/snippet}
{#snippet h1(e: TradeReturns)}{@render returnCell(e, e.returns[1])}{/snippet}
{#snippet h2(e: TradeReturns)}{@render returnCell(e, e.returns[2])}{/snippet}
{#snippet h3(e: TradeReturns)}{@render returnCell(e, e.returns[3])}{/snippet}

{#snippet returnCell(e: TradeReturns, h: HorizonReturn | undefined)}
	{#if !h}
		<span class="text-muted-foreground">—</span>
	{:else if h.status === 'ok'}
		<span title={horizonTitle(e, h)}>{signedPercent(value(h))}</span>
	{:else}
		<span class="text-xs text-muted-foreground" title={horizonTitle(e, h)}>
			{STATUS_TEXT[h.status] ?? '—'}
		</span>
	{/if}
{/snippet}

<section class="space-y-3" aria-labelledby="returns-heading">
	<div class="flex flex-wrap items-baseline gap-x-4 gap-y-2">
		<h2 id="returns-heading" class="text-lg font-semibold">Returns after open-market trades</h2>
		{#if data && events.length}
			<div class="flex flex-wrap items-center gap-3 text-sm">
				{#if bench}
					<div class="flex overflow-hidden rounded-md border" role="group" aria-label="Show">
						<button
							type="button"
							class="px-2.5 py-1 text-xs hover:bg-muted aria-pressed:bg-foreground aria-pressed:text-background"
							aria-pressed={measure === 'excess'}
							onclick={() => (measure = 'excess')}
						>
							vs {bench}
						</button>
						<button
							type="button"
							class="px-2.5 py-1 text-xs hover:bg-muted aria-pressed:bg-foreground aria-pressed:text-background"
							aria-pressed={measure === 'ret'}
							onclick={() => (measure = 'ret')}
						>
							Return
						</button>
					</div>
				{/if}
				{#if data.benchmarks.length > 1}
					<label class="flex items-center gap-1.5">
						<span class="text-xs text-muted-foreground">Benchmark</span>
						<select
							class="h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
							value={benchmark ?? data.benchmarks[0]}
							onchange={(e) => (benchmark = e.currentTarget.value)}
						>
							{#each data.benchmarks as b (b)}
								<option value={b}>{b}</option>
							{/each}
						</select>
					</label>
				{/if}
				<label class="flex items-center gap-1.5">
					<input type="checkbox" bind:checked={includePlanned} />
					Count 10b5-1 plan trades in the averages
				</label>
			</div>
		{/if}
	</div>

	{#if error}
		<p class="text-sm text-destructive" role="alert">Could not load returns: {error}</p>
	{:else if !data}
		<p class="text-sm text-muted-foreground">Loading…</p>
	{:else if events.length === 0}
		<p class="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
			No open-market purchases or sales of shares by this insider.
		</p>
	{:else}
		<p class="max-w-3xl text-xs text-muted-foreground">
			From the first opening price after each filing became public (the next trading day when
			EDGAR's acceptance time is unknown) to the close 5, 20, 60 and 120 trading days later, with
			dividends.
			{#if bench}“vs {bench}” is the difference from {bench} over the same days.{/if}
			{#if !data.benchmark && data.benchmarks.length}
				There are no prices for {benchmark ?? data.benchmarks[0]} yet, so only plain returns are shown.
			{/if}
			{measured} of {events.length} filings have prices.
		</p>

		{#if measured}
			<div class="grid gap-4 md:grid-cols-2">
				{#each sides as side (side)}
					{@const rows = summaryFor(side)}
					{#if rows.every((s) => s.ret.count === 0)}
						<p class="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
							{side === 'buy' ? 'Purchases' : 'Sales'}: nothing to average.
							{#if !includePlanned && events.some((e) => e.side === side && e.planned === e.trades && e.status === 'ok')}
								Every one with prices was under a 10b5-1 plan; tick “Count 10b5-1 plan trades” to
								include them.
							{:else}
								None has prices for 5 trading days after the disclosure yet.
							{/if}
						</p>
					{:else}
						<div class="overflow-x-auto rounded-lg border">
							<table class="w-full text-sm">
								<caption class="px-3 pt-2 text-left text-sm font-medium">
									After {side === 'buy' ? 'purchases' : 'sales'}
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
										<th class="px-3 py-1 text-left font-normal text-muted-foreground">Average</th>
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
										<th class="px-3 py-1 text-left font-normal text-muted-foreground">
											{shown === 'excess' ? `Beat ${bench}` : 'Went up'}
										</th>
										{#each rows as s (s.days)}
											<td class="px-3 py-1 text-right">{share(stats(s).positive)}</td>
										{/each}
									</tr>
									<tr>
										<th
											class="px-3 py-1 text-left font-normal text-muted-foreground"
											title="Standard error of the average: with few trades, averages swing widely"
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
										<th class="px-3 py-1 pb-2 text-left font-normal text-muted-foreground">
											Filings
										</th>
										{#each rows as s (s.days)}
											<td class="px-3 py-1 pb-2 text-right text-muted-foreground">
												{stats(s).count}
											</td>
										{/each}
									</tr>
								</tbody>
							</table>
						</div>
					{/if}
				{/each}
			</div>
			<p class="text-xs text-muted-foreground">
				Averages count each filing once{includePlanned
					? ''
					: ', leaving out filings whose trades were all under a 10b5-1 plan'}, and leave out prices
				that don't match the filings. Past returns after an insider's trades say little about the
				next one, least of all from a handful of trades.
			</p>
		{/if}

		<Disclaimer />

		<DataTable
			rows={events}
			{columns}
			filename="carney-insider-{cik}-returns.csv"
			empty="No trades."
		/>
	{/if}
</section>
