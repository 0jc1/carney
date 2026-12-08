<script lang="ts">
	/** The attempt log (BT-7): every run, kept for good, with how many variants of its strategy
	 * were tried; pick up to five to compare (BT-12). */
	import { goto } from '$app/navigation';
	import { api, unwrap } from '#lib/api/client.js';
	import type { RunSummary } from '#lib/api/types.js';
	import { ACTIVE, STATUS_LABELS } from '#lib/backtests.js';
	import DataTable from '#lib/components/DataTable.svelte';
	import Disclaimer from '#lib/components/Disclaimer.svelte';
	import type { Column } from '#lib/components/data-table.js';
	import { dateTime, day, ratioText, signedPercent } from '#lib/format.js';

	const MAX_COMPARE = 5;

	let runs = $state<RunSummary[] | null>(null);
	let total = $state(0);
	let error = $state('');
	let strategy = $state('');
	let picked = $state<number[]>([]);

	async function load() {
		try {
			const page = unwrap(await api.GET('/api/backtests', { params: { query: { limit: 500 } } }));
			runs = page.items;
			total = page.total;
			error = '';
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		}
	}

	$effect(() => {
		void load();
		const timer = setInterval(() => {
			if (runs?.some((r) => ACTIVE.has(r.status))) void load();
		}, 3000);
		return () => clearInterval(timer);
	});

	const strategies = $derived(
		[...new Map((runs ?? []).map((r) => [r.strategy, r.title])).entries()].sort((a, b) =>
			a[1].localeCompare(b[1])
		)
	);
	const shown = $derived((runs ?? []).filter((r) => !strategy || r.strategy === strategy));

	function toggle(id: number) {
		picked = picked.includes(id)
			? picked.filter((p) => p !== id)
			: picked.length < MAX_COMPARE
				? [...picked, id]
				: picked;
	}

	function full(r: RunSummary) {
		return r.metrics?.periods.full ?? null;
	}

	function holdout(r: RunSummary) {
		return r.metrics?.periods.holdout ?? null;
	}

	const columns: Column<RunSummary>[] = [
		{ id: 'pick', label: '', value: (r) => picked.includes(r.id), cell: pickCell, sortable: false },
		{ id: 'id', label: 'Run', value: (r) => r.id, cell: idCell },
		{ id: 'strategy', label: 'Strategy', value: (r) => r.title },
		{ id: 'status', label: 'Status', value: (r) => r.status, cell: statusCell },
		{
			id: 'period',
			label: 'Period',
			value: (r) => r.start,
			cell: periodCell,
			csv: (r) => `${r.start} ${r.end ?? ''}`,
			class: 'hidden md:table-cell'
		},
		{
			id: 'variants',
			label: 'Variants tried',
			value: (r) => r.attempts.variants,
			cell: variantsCell,
			align: 'right'
		},
		{
			id: 'total',
			label: 'Return',
			value: (r) => full(r)?.total_return ?? null,
			cell: returnCell,
			align: 'right'
		},
		{
			id: 'excess',
			label: 'Vs benchmark',
			value: (r) => full(r)?.excess_return ?? null,
			cell: excessCell,
			align: 'right',
			class: 'hidden sm:table-cell'
		},
		{
			id: 'sharpe',
			label: 'Sharpe',
			value: (r) => full(r)?.sharpe ?? null,
			cell: sharpeCell,
			align: 'right',
			class: 'hidden lg:table-cell'
		},
		{
			id: 'drawdown',
			label: 'Max drawdown',
			value: (r) => full(r)?.max_drawdown ?? null,
			cell: drawdownCell,
			align: 'right',
			class: 'hidden lg:table-cell'
		},
		{
			id: 'holdout',
			label: 'Holdout return',
			value: (r) => holdout(r)?.total_return ?? null,
			cell: holdoutCell,
			align: 'right',
			class: 'hidden md:table-cell'
		},
		{
			id: 'created',
			label: 'Created',
			value: (r) => r.created_at,
			cell: createdCell,
			class: 'hidden xl:table-cell'
		}
	];
</script>

<svelte:head><title>Backtests · carney</title></svelte:head>

{#snippet pickCell(r: RunSummary)}
	<input
		type="checkbox"
		aria-label="Compare run {r.id}"
		checked={picked.includes(r.id)}
		disabled={!r.metrics || (!picked.includes(r.id) && picked.length >= MAX_COMPARE)}
		onchange={() => toggle(r.id)}
	/>
{/snippet}
{#snippet idCell(r: RunSummary)}
	<a href="/backtests/{r.id}" class="underline">#{r.id}</a>
{/snippet}
{#snippet statusCell(r: RunSummary)}
	<span class={r.status === 'failed' ? 'text-destructive' : ''} title={r.error ?? undefined}>
		{STATUS_LABELS[r.status] ?? r.status}{ACTIVE.has(r.status)
			? ` ${Math.round(r.progress * 100)}%`
			: ''}
	</span>
{/snippet}
{#snippet periodCell(r: RunSummary)}
	<span class="whitespace-nowrap">{day(r.start)} – {r.end ? day(r.end) : 'latest'}</span>
{/snippet}
{#snippet variantsCell(r: RunSummary)}
	<span
		class={r.attempts.variants > 1 ? 'font-medium text-estimate' : ''}
		title="{r.attempts.variants} parameter sets tried on overlapping periods, in {r.attempts
			.runs} runs"
	>
		{r.attempts.variants}
	</span>
{/snippet}
{#snippet returnCell(r: RunSummary)}
	{signedPercent(full(r)?.total_return)}
{/snippet}
{#snippet excessCell(r: RunSummary)}
	{signedPercent(full(r)?.excess_return)}
{/snippet}
{#snippet sharpeCell(r: RunSummary)}
	{ratioText(full(r)?.sharpe)}
{/snippet}
{#snippet drawdownCell(r: RunSummary)}
	{signedPercent(full(r)?.max_drawdown)}
{/snippet}
{#snippet holdoutCell(r: RunSummary)}
	<span class="font-medium">{signedPercent(holdout(r)?.total_return)}</span>
{/snippet}
{#snippet createdCell(r: RunSummary)}
	<span class="whitespace-nowrap">{dateTime(r.created_at)}</span>
{/snippet}

<div class="space-y-4">
	<header class="space-y-2">
		<div class="flex flex-wrap items-baseline justify-between gap-2">
			<h1 class="text-2xl font-semibold tracking-tight">Backtests</h1>
			<a
				href="/backtests/new"
				class="rounded-md bg-foreground px-3 py-1.5 text-sm text-background hover:opacity-90"
			>
				New backtest
			</a>
		</div>
		<p class="max-w-3xl text-sm text-muted-foreground">
			Every run is kept. “Variants tried” counts the different parameter sets of the same strategy
			run on overlapping periods: the more you try, the more likely the best one is luck. The
			holdout return is the only out-of-sample evidence.
		</p>
		<Disclaimer />
	</header>

	{#if error}
		<p class="text-sm text-destructive" role="alert">Could not load the backtests: {error}</p>
	{:else if !runs}
		<p class="text-sm text-muted-foreground">Loading…</p>
	{:else if runs.length === 0}
		<p class="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
			No backtests yet. <a href="/backtests/new" class="underline">Run one</a>, or start from an
			insider cluster rule on the screeners page, a fund’s page, or the feed’s filters.
		</p>
	{:else}
		<div class="flex flex-wrap items-center gap-3 text-sm">
			<select
				class="h-8 rounded-md border bg-background px-2 text-sm"
				aria-label="Strategy"
				bind:value={strategy}
			>
				<option value="">All strategies</option>
				{#each strategies as [name, title] (name)}
					<option value={name}>{title}</option>
				{/each}
			</select>
			<button
				type="button"
				class="rounded-md border px-3 py-1 hover:bg-muted disabled:opacity-50"
				disabled={picked.length < 2}
				onclick={() => goto(`/backtests/compare?ids=${picked.join(',')}`)}
			>
				Compare {picked.length ? `(${picked.length})` : ''}
			</button>
			<span class="text-xs text-muted-foreground">Tick up to {MAX_COMPARE} finished runs.</span>
			{#if total > runs.length}
				<span class="text-xs text-muted-foreground">The latest {runs.length} of {total}.</span>
			{/if}
		</div>
		<DataTable
			rows={shown}
			{columns}
			filename="carney-backtests.csv"
			sort={{ id: 'id', descending: true }}
		/>
	{/if}
</div>
