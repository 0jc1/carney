<script lang="ts">
	/** A run's trade log (BT-5), paged and sorted on the server, with its filings linked (UI-9). */
	import { api, unwrap } from '#lib/api/client.js';
	import type { TradePage, TradeRow } from '#lib/api/types.js';
	import { EXIT_LABELS } from '#lib/backtests.js';
	import { day, integer, money, signedPercent } from '#lib/format.js';

	let { runId }: { runId: number } = $props();

	type Sort = 'entry_date' | 'exit_date' | 'ret' | 'invested' | 'days' | 'ticker';
	const PAGE = 100;

	let sort = $state<Sort>('entry_date');
	let order = $state<'asc' | 'desc'>('asc');
	let exitReason = $state('');
	let q = $state('');
	let offset = $state(0);
	let result = $state<TradePage | null>(null);
	let error = $state('');
	let request = 0;

	const filters = $derived({
		...(exitReason ? { exit_reason: exitReason } : {}),
		...(q.trim() ? { q: q.trim() } : {})
	});

	$effect(() => {
		const query = { ...filters, sort, order, offset, limit: PAGE };
		const mine = ++request;
		api
			.GET('/api/backtests/{run_id}/trades', { params: { path: { run_id: runId }, query } })
			.then(unwrap)
			.then((page) => {
				if (mine === request) {
					result = page;
					error = '';
				}
			})
			.catch((e: unknown) => {
				if (mine === request) error = e instanceof Error ? e.message : String(e);
			});
	});

	const csvHref = $derived(
		`/api/backtests/${runId}/trades.csv?${new URLSearchParams(filters as Record<string, string>)}`
	);

	function sortBy(column: Sort) {
		if (sort === column) order = order === 'asc' ? 'desc' : 'asc';
		else {
			sort = column;
			order = column === 'ticker' || column === 'entry_date' ? 'asc' : 'desc';
		}
		offset = 0;
	}

	function ariaSort(column: Sort): 'ascending' | 'descending' | 'none' {
		return sort === column ? (order === 'asc' ? 'ascending' : 'descending') : 'none';
	}

	const COLUMNS: { id: Sort; label: string; help: string; right?: boolean; hide?: boolean }[] = [
		{
			id: 'ticker',
			label: 'Security',
			help: 'The security bought (its ticker, or the name disclosed)'
		},
		{ id: 'entry_date', label: 'Entry', help: 'First purchase, at that day’s open' },
		{ id: 'exit_date', label: 'Exit', help: 'Sold out (at the open, or the close for a hold)' },
		{
			id: 'days',
			label: 'Days',
			help: 'Trading days held, counting the entry day',
			right: true,
			hide: true
		},
		{ id: 'invested', label: 'Invested', help: 'Dollars paid, costs included', right: true },
		{ id: 'ret', label: 'Return', help: 'Proceeds over dollars invested, costs in', right: true }
	];

	const control =
		'h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50';
	const button =
		'rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:pointer-events-none disabled:opacity-50';
</script>

<section class="space-y-2" aria-labelledby="trades-heading">
	<div class="flex flex-wrap items-center gap-3">
		<h2 id="trades-heading" class="text-lg font-semibold">Trades</h2>
		<input
			class="{control} w-40"
			type="search"
			placeholder="Ticker or name"
			aria-label="Find a security"
			value={q}
			onchange={(e) => {
				q = e.currentTarget.value;
				offset = 0;
			}}
		/>
		<select
			class={control}
			aria-label="Exit reason"
			value={exitReason}
			onchange={(e) => {
				exitReason = e.currentTarget.value;
				offset = 0;
			}}
		>
			<option value="">Any exit</option>
			{#each Object.entries(EXIT_LABELS) as [value, label] (value)}
				<option {value}>{label}</option>
			{/each}
		</select>
		<span class="text-sm text-muted-foreground">
			{result ? `${integer(result.total)} position${result.total === 1 ? '' : 's'}` : ''}
		</span>
		<a href={csvHref} class="ml-auto text-sm underline" download>Download CSV</a>
	</div>

	{#if error}
		<p class="text-sm text-destructive" role="alert">Could not load trades: {error}</p>
	{/if}

	<div class="overflow-x-auto rounded-lg border">
		<table class="w-full text-sm">
			<thead>
				<tr class="text-xs text-muted-foreground">
					{#each COLUMNS as c (c.id)}
						<th
							class="px-3 py-1.5 font-normal {c.right ? 'text-right' : 'text-left'} {c.hide
								? 'hidden sm:table-cell'
								: ''}"
							aria-sort={ariaSort(c.id)}
							title={c.help}
						>
							<button type="button" class="hover:text-foreground" onclick={() => sortBy(c.id)}>
								{c.label}{sort === c.id ? (order === 'asc' ? ' ↑' : ' ↓') : ''}
							</button>
						</th>
					{/each}
					<th class="hidden px-3 py-1.5 text-left font-normal md:table-cell">Why it ended</th>
					<th class="hidden px-3 py-1.5 text-left font-normal md:table-cell">Filings</th>
				</tr>
			</thead>
			<tbody class="tabular">
				{#each result?.items ?? [] as t (t.seq)}
					{@render row(t)}
				{:else}
					<tr>
						<td colspan="8" class="px-3 py-6 text-center text-muted-foreground">
							{result ? 'No trades.' : 'Loading…'}
						</td>
					</tr>
				{/each}
			</tbody>
		</table>
	</div>

	{#if result && result.total > PAGE}
		<div class="flex items-center gap-3 text-sm">
			<button
				type="button"
				class={button}
				disabled={offset === 0}
				onclick={() => (offset = Math.max(0, offset - PAGE))}
			>
				Previous
			</button>
			<span class="text-muted-foreground">
				{integer(offset + 1)}–{integer(Math.min(offset + PAGE, result.total))} of {integer(
					result.total
				)}
			</span>
			<button
				type="button"
				class={button}
				disabled={offset + PAGE >= result.total}
				onclick={() => (offset += PAGE)}
			>
				Next
			</button>
		</div>
	{/if}
</section>

{#snippet row(t: TradeRow)}
	<tr class="border-t align-top">
		<td class="px-3 py-1">
			<span class="font-medium">{t.ticker ?? '—'}</span>
			{#if t.label && t.label !== t.ticker}
				<div class="text-xs text-muted-foreground">{t.label}</div>
			{/if}
		</td>
		<td class="px-3 py-1 whitespace-nowrap">{day(t.entry_date)}</td>
		<td class="px-3 py-1 whitespace-nowrap">{t.exit_date ? day(t.exit_date) : 'held'}</td>
		<td class="hidden px-3 py-1 text-right sm:table-cell">{integer(t.days)}</td>
		<td class="px-3 py-1 text-right">{money(t.invested)}</td>
		<td class="px-3 py-1 text-right {t.ret === null ? '' : t.ret >= 0 ? 'text-buy' : 'text-sell'}">
			{signedPercent(t.ret)}
		</td>
		<td class="hidden px-3 py-1 md:table-cell">{EXIT_LABELS[t.exit_reason] ?? t.exit_reason}</td>
		<td class="hidden max-w-xs px-3 py-1 text-xs md:table-cell">
			{#if t.filings.length}
				{#each t.filings as f, i (f.accession)}
					{i ? ' ' : ''}{#if f.url}<a
							href={f.url}
							target="_blank"
							rel="noopener noreferrer"
							class="underline"
						>
							{f.accession}
						</a>{:else}{f.accession}{/if}
				{/each}
			{:else}
				<span class="text-muted-foreground">{t.ref ?? ''}</span>
			{/if}
		</td>
	</tr>
{/snippet}
