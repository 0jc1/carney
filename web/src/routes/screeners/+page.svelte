<script lang="ts">
	/** Screeners (UI-7). The 13F consensus screener (AN-3): what managers held, bought, sold and
	 * newly opened most in a quarter. Other screeners are not built yet. */
	import { api, unwrap } from '#lib/api/client.js';
	import type { ConsensusPage, ConsensusQuery, ConsensusRow } from '#lib/api/types.js';
	import Freshness from '#lib/components/Freshness.svelte';
	import * as Table from '#lib/components/ui/table/index.js';
	import {
		KIND_LABELS,
		SPLIT_FLAG_LABELS,
		day,
		integer,
		money,
		moneyExact,
		quarterLabel
	} from '#lib/format.js';

	type View = NonNullable<ConsensusQuery['view']>;
	type Kind = NonNullable<ConsensusQuery['kind']>;

	const VIEWS: { value: View; label: string; title: string }[] = [
		{ value: 'held', label: 'Most held', title: 'Held by the most managers' },
		{
			value: 'bought',
			label: 'Most bought',
			title: 'Largest net buying in dollars: bought minus sold by managers that filed both quarters'
		},
		{ value: 'sold', label: 'Most sold', title: 'Largest net selling in dollars' },
		{ value: 'new', label: 'New positions', title: 'Opened by the most managers this quarter' }
	];
	const MIN_HOLDERS = [1, 5, 10, 25, 50, 100, 250];
	const PAGE = 100;

	let quarter = $state('');
	let view = $state<View>('held');
	let kind = $state<Kind>('SH');
	let minHolders = $state(1);
	let offset = $state(0);
	let result = $state<ConsensusPage | null>(null);
	let error = $state('');
	let loading = $state(false);
	let request = 0;

	const query = $derived<ConsensusQuery>({
		quarter: quarter || null,
		view,
		kind,
		min_holders: minHolders
	});

	$effect(() => {
		const params = { ...query, offset, limit: PAGE };
		const mine = ++request;
		loading = true;
		api
			.GET('/api/screeners/13f', { params: { query: params } })
			.then(unwrap)
			.then((found) => {
				if (mine !== request) return;
				result = found;
				error = '';
			})
			.catch((e: unknown) => {
				if (mine === request) error = e instanceof Error ? e.message : String(e);
			})
			.finally(() => {
				if (mine === request) loading = false;
			});
	});

	const csvHref = $derived.by(() => {
		const pairs: string[] = [];
		for (const [key, value] of Object.entries(query)) {
			if (value === null || value === undefined) continue;
			pairs.push(`${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`);
		}
		return `/api/screeners/13f.csv?${pairs.join('&')}`;
	});

	const done = $derived(result?.completeness ?? null);

	function reset() {
		offset = 0;
	}

	function rowKey(r: ConsensusRow): string {
		return `${r.position_key}|${r.kind}`;
	}

	const control =
		'h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50';
	const button =
		'rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:pointer-events-none disabled:opacity-50';
	const sorted = 'font-semibold';
</script>

<svelte:head><title>Screeners · carney</title></svelte:head>

<div class="space-y-6">
	<header class="space-y-1">
		<h1 class="text-2xl font-semibold tracking-tight">Screeners</h1>
		<p class="text-sm text-muted-foreground">
			13F consensus: what institutional managers held, bought and sold most in a quarter, from their
			13F holdings reports. Insider clusters, activist stakes, Congress trades and Form 144
			screeners are not built yet.
		</p>
		<Freshness source="sec-13f" noun="13F filings" />
	</header>

	<section class="space-y-3">
		<div class="flex flex-wrap items-center gap-2 text-sm" role="group" aria-label="View">
			{#each VIEWS as v (v.value)}
				<button
					type="button"
					class="{button} {view === v.value ? 'bg-muted font-medium' : ''}"
					aria-pressed={view === v.value}
					title={v.title}
					onclick={() => {
						view = v.value;
						reset();
					}}
				>
					{v.label}
				</button>
			{/each}
		</div>

		<div class="flex flex-wrap items-center gap-2 text-sm">
			<label class="flex items-center gap-1">
				<span class="text-muted-foreground">Quarter (period of report)</span>
				<select
					class={control}
					value={result?.quarter ?? quarter}
					onchange={(e) => {
						quarter = e.currentTarget.value;
						reset();
					}}
				>
					{#each result?.quarters ?? [] as q (q)}
						<option value={q}>
							{quarterLabel(q)}{q === done?.latest_complete ? ' (latest complete)' : ''}
						</option>
					{/each}
				</select>
			</label>
			<select class={control} bind:value={kind} onchange={reset} aria-label="Which positions">
				<option value="SH">Shares</option>
				<option value="PRN">Principal (bonds)</option>
				<option value="CALL">Calls</option>
				<option value="PUT">Puts</option>
			</select>
			<label class="flex items-center gap-1">
				<span class="text-muted-foreground">
					{view === 'new' ? 'At least this many new holders' : 'At least this many holders'}
				</span>
				<select class={control} bind:value={minHolders} onchange={reset}>
					{#each MIN_HOLDERS as n (n)}
						<option value={n}>{n}</option>
					{/each}
				</select>
			</label>
			<span class="text-muted-foreground">
				{result ? `${integer(result.total)} securities` : ''}{loading ? ' · loading…' : ''}
			</span>
			<a href={csvHref} class="ml-auto underline" download>Download CSV</a>
		</div>

		{#if done && result}
			{#if !done.past_deadline}
				<p class="text-sm text-estimate" role="status">
					{quarterLabel(result.quarter)} is incomplete: reports are due by {day(done.deadline)}, 45
					days after the quarter’s end. {integer(done.managers)} managers have filed so far, against
					{integer(done.previous_managers)} for {quarterLabel(result.previous)}, so these numbers
					will change.
				</p>
			{:else if done.latest_complete && result.quarter > done.latest_complete}
				<p class="text-sm text-estimate" role="status">
					Fewer managers have filed for {quarterLabel(result.quarter)} ({integer(done.managers)})
					than usual; the numbers may be incomplete.
				</p>
			{/if}
			<p class="text-xs text-muted-foreground">
				{integer(done.managers)} managers reported for {quarterLabel(result.quarter)} and
				{integer(done.previous_managers)} for {quarterLabel(result.previous)}. Holders are managers;
				buying and selling count only managers that reported both quarters, with shares adjusted for
				splits, valued at each manager’s own price (value over shares). Managers reporting for the
				first time are counted as holders, not buyers.
			</p>
		{/if}

		{#if error}
			<p class="text-sm text-destructive" role="alert">
				{error.startsWith('404')
					? 'No 13F quarters are summarized yet.'
					: `Could not load: ${error}`}
			</p>
		{/if}

		<div class={loading && result ? 'opacity-60 transition-opacity' : ''}>
			<Table.Root>
				<Table.Header>
					<Table.Row>
						<Table.Head>Security</Table.Head>
						<Table.Head
							class="text-right {view === 'held' ? sorted : ''}"
							title="Managers holding it at the quarter end"
						>
							Holders
						</Table.Head>
						<Table.Head
							class="text-right {view === 'new' ? sorted : ''}"
							title="Managers that did not hold it the quarter before"
						>
							New
						</Table.Head>
						<Table.Head class="text-right">Added</Table.Head>
						<Table.Head class="text-right">Reduced</Table.Head>
						<Table.Head
							class="text-right"
							title="Managers that held it the quarter before, not now"
						>
							Sold out
						</Table.Head>
						<Table.Head
							class="text-right"
							title="Market value held at the quarter end, as reported"
						>
							Value
						</Table.Head>
						<Table.Head
							class="text-right {view === 'bought' || view === 'sold' ? sorted : ''}"
							title="Bought minus sold, in dollars at each manager’s implied price"
						>
							Net bought
						</Table.Head>
					</Table.Row>
				</Table.Header>
				<Table.Body>
					{#each result?.items ?? [] as r (rowKey(r))}
						<Table.Row class="align-top">
							<Table.Cell class="max-w-xs whitespace-normal">
								{#if r.ticker}<span class="font-semibold">{r.ticker}</span>{/if}
								{#if r.issuer_cik}
									<a href="/company/{r.issuer_cik}" class="hover:underline">{r.name ?? '—'}</a>
								{:else}
									<span>{r.name ?? '—'}</span>
								{/if}
								<div class="text-xs text-muted-foreground">
									{KIND_LABELS[r.kind] ?? r.kind}
									{#if r.cusip}· {r.cusip}{/if}
									{#if r.split_factor !== 1}
										· split {r.split_factor >= 1
											? `${r.split_factor}:1`
											: `1:${Math.round(1 / r.split_factor)}`}
									{/if}
									{#each r.flags as flag (flag)}
										<span class="text-estimate" title={SPLIT_FLAG_LABELS[flag] ?? flag}>
											· {flag.replace('_', ' ')}
										</span>
									{/each}
								</div>
							</Table.Cell>
							<Table.Cell
								class="tabular text-right"
								title="{integer(r.prev_holders)} held it the quarter before; {integer(
									r.first_report
								)} reported for the first time"
							>
								{integer(r.holders)}
							</Table.Cell>
							<Table.Cell class="tabular text-right">{integer(r.new_holders)}</Table.Cell>
							<Table.Cell class="tabular text-right">{integer(r.added)}</Table.Cell>
							<Table.Cell class="tabular text-right">{integer(r.reduced)}</Table.Cell>
							<Table.Cell class="tabular text-right">{integer(r.sold_out)}</Table.Cell>
							<Table.Cell class="tabular text-right" title={moneyExact(r.value)}>
								{money(r.value)}
							</Table.Cell>
							<Table.Cell
								class="tabular text-right {r.net > 0 ? 'text-buy' : r.net < 0 ? 'text-sell' : ''}"
								title="Bought {moneyExact(r.bought)}, sold {moneyExact(r.sold)}"
							>
								{r.net > 0 ? '+' : ''}{money(r.net)}
							</Table.Cell>
						</Table.Row>
					{:else}
						<Table.Row>
							<Table.Cell colspan={8} class="py-6 text-center text-muted-foreground">
								{loading ? 'Loading…' : 'No securities match.'}
							</Table.Cell>
						</Table.Row>
					{/each}
				</Table.Body>
			</Table.Root>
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
</div>
