<script lang="ts">
	/** A fund's positions in one quarter with their changes (UI-4, 13F-5): paged and sorted on
	 * the server, filterable, exportable to CSV, each row expandable to the position's history. */
	import { api, unwrap } from '#lib/api/client.js';
	import type { FundHolding, HoldingsPage, HoldingsQuery, PositionPoint } from '#lib/api/types.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import {
		CHANGE_LABELS,
		KIND_LABELS,
		integer,
		money,
		moneyExact,
		percent,
		quarterLabel,
		shares,
		signedPercent
	} from '#lib/format.js';

	type Sort = NonNullable<HoldingsQuery['sort']>;
	type Kind = NonNullable<HoldingsQuery['kind']>;

	let {
		cik,
		quarter,
		onPage
	}: { cik: string; quarter: string; onPage?: (page: HoldingsPage) => void } = $props();

	const PAGE = 100;
	let kind = $state<Kind>('long');
	let change = $state('');
	let q = $state('');
	let sort = $state<Sort>('value');
	let descending = $state(true);
	let offset = $state(0);
	let page = $state<HoldingsPage | null>(null);
	let error = $state('');
	let loading = $state(false);
	let open = $state<string | null>(null);
	let history = $state<PositionPoint[] | null>(null);
	let request = 0;

	const query = $derived<HoldingsQuery>({
		quarter,
		kind,
		change: change ? [change] : null,
		q: q.trim() || null,
		sort,
		order: descending ? 'desc' : 'asc'
	});

	$effect(() => {
		const params = { ...query, offset, limit: PAGE };
		const mine = ++request;
		loading = true;
		api
			.GET('/api/managers/{cik}/holdings', { params: { path: { cik }, query: params } })
			.then(unwrap)
			.then((found) => {
				if (mine !== request) return;
				page = found;
				error = '';
				onPage?.(found);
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
			for (const v of Array.isArray(value) ? value : [value])
				pairs.push(`${encodeURIComponent(key)}=${encodeURIComponent(String(v))}`);
		}
		return `/api/managers/${cik}/holdings.csv?${pairs.join('&')}`;
	});

	function sortBy(column: Sort) {
		if (sort === column) descending = !descending;
		else {
			sort = column;
			descending = column !== 'name' && column !== 'ticker';
		}
		offset = 0;
	}

	function rowKey(h: FundHolding): string {
		return `${h.position_key}|${h.kind}`;
	}

	async function toggle(h: FundHolding) {
		const key = rowKey(h);
		if (open === key) {
			open = null;
			return;
		}
		open = key;
		history = null;
		const found = await api
			.GET('/api/managers/{cik}/positions', {
				params: { path: { cik }, query: { key: h.position_key } }
			})
			.then(unwrap)
			.catch(() => []);
		if (open === key) history = found.filter((p) => p.kind === h.kind);
	}

	const control =
		'h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50';
	const button =
		'rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:pointer-events-none disabled:opacity-50';
	const changeClass: Record<string, string> = {
		new: 'text-buy',
		added: 'text-buy',
		reduced: 'text-sell',
		sold_out: 'text-sell'
	};
</script>

{#snippet head(label: string, column: Sort, right = false, title = '')}
	<Table.Head
		class={right ? 'text-right' : ''}
		aria-sort={sort === column ? (descending ? 'descending' : 'ascending') : 'none'}
		{title}
	>
		<button type="button" class="font-medium hover:underline" onclick={() => sortBy(column)}>
			{label}{sort === column ? (descending ? ' ↓' : ' ↑') : ''}
		</button>
	</Table.Head>
{/snippet}

<div class="space-y-3">
	<div class="flex flex-wrap items-center gap-2 text-sm">
		<select
			class={control}
			bind:value={kind}
			onchange={() => (offset = 0)}
			aria-label="Which positions"
		>
			<option value="long">Shares and principal</option>
			<option value="options">Options</option>
			<option value="SH">Shares only</option>
			<option value="PRN">Principal (bonds) only</option>
			<option value="CALL">Calls</option>
			<option value="PUT">Puts</option>
		</select>
		<select class={control} bind:value={change} onchange={() => (offset = 0)} aria-label="Change">
			<option value="">Any change</option>
			{#each Object.entries(CHANGE_LABELS) as [value, c] (value)}
				<option {value}>{c.label}</option>
			{/each}
		</select>
		<input
			type="search"
			class="{control} w-56"
			placeholder="Ticker, name or CUSIP"
			bind:value={q}
			oninput={() => (offset = 0)}
		/>
		<span class="text-muted-foreground">
			{page ? `${integer(page.total)} positions` : ''}{loading ? ' · loading…' : ''}
		</span>
		<a href={csvHref} class="ml-auto underline" download>Download CSV</a>
	</div>

	{#if error}<p class="text-sm text-destructive" role="alert">Could not load: {error}</p>{/if}

	<div class={loading && page ? 'opacity-60 transition-opacity' : ''}>
		<Table.Root>
			<Table.Header>
				<Table.Row>
					{@render head('Security', 'name')}
					{@render head('Shares', 'shares', true)}
					{@render head('Value', 'value', true, 'Market value at the quarter end, as reported')}
					{@render head('Weight', 'weight', true, 'Share of the long value (shares and principal)')}
					<Table.Head>Change</Table.Head>
					{@render head(
						'Δ shares',
						'change_shares',
						true,
						'Change in shares from the quarter before, after splits'
					)}
					{@render head('Δ %', 'change_pct', true)}
					{@render head(
						page ? `${quarterLabel(page.previous)} value` : 'Previous value',
						'prev_value',
						true
					)}
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each page?.items ?? [] as h (rowKey(h))}
					<Table.Row class="align-top">
						<Table.Cell class="max-w-xs whitespace-normal">
							<button
								type="button"
								class="mr-1 text-xs text-muted-foreground"
								aria-expanded={open === rowKey(h)}
								aria-label="History of this position"
								onclick={() => toggle(h)}
							>
								{open === rowKey(h) ? '▾' : '▸'}
							</button>
							{#if h.ticker}<span class="font-semibold">{h.ticker}</span>{/if}
							{#if h.issuer_cik}
								<a href="/company/{h.issuer_cik}" class="hover:underline">{h.name ?? '—'}</a>
							{:else}
								<span>{h.name ?? '—'}</span>
							{/if}
							<div class="text-xs text-muted-foreground">
								{KIND_LABELS[h.kind] ?? h.kind}
								{#if h.title_of_class}· {h.title_of_class}{/if}
								{#if h.cusip}· {h.cusip}{/if}
								{#if h.split_factor !== 1}
									· split {h.split_factor >= 1
										? `${h.split_factor}:1`
										: `1:${Math.round(1 / h.split_factor)}`}
								{/if}
							</div>
						</Table.Cell>
						<Table.Cell class="tabular text-right">{shares(h.shares)}</Table.Cell>
						<Table.Cell class="tabular text-right" title={moneyExact(h.value)}>
							{money(h.value)}
						</Table.Cell>
						<Table.Cell class="tabular text-right">{percent(h.weight)}</Table.Cell>
						<Table.Cell>
							<span
								class="text-xs font-medium {changeClass[h.change] ?? 'text-muted-foreground'}"
								title={CHANGE_LABELS[h.change]?.title}
							>
								{CHANGE_LABELS[h.change]?.label ?? h.change}
							</span>
						</Table.Cell>
						<Table.Cell class="tabular text-right">
							{h.change_shares === null
								? '—'
								: (h.change_shares > 0 ? '+' : '') + shares(h.change_shares)}
						</Table.Cell>
						<Table.Cell class="tabular text-right">{signedPercent(h.change_pct)}</Table.Cell>
						<Table.Cell class="tabular text-right" title={moneyExact(h.prev_value)}>
							{h.change === 'first_report' || h.change === 'new' ? '—' : money(h.prev_value)}
						</Table.Cell>
					</Table.Row>
					{#if open === rowKey(h)}
						<Table.Row>
							<Table.Cell colspan={8} class="bg-muted/40">
								{#if history === null}
									<span class="text-xs text-muted-foreground">Loading history…</span>
								{:else if history.length === 0}
									<span class="text-xs text-muted-foreground">No history.</span>
								{:else}
									<table class="text-xs">
										<caption class="mb-1 text-left text-muted-foreground">
											As reported each quarter (shares not adjusted for later splits)
										</caption>
										<thead>
											<tr class="text-muted-foreground">
												<th class="pr-6 text-left font-normal">Quarter</th>
												<th class="pr-6 text-right font-normal">Shares</th>
												<th class="text-right font-normal">Value</th>
											</tr>
										</thead>
										<tbody>
											{#each history as point (point.quarter)}
												<tr>
													<td class="pr-6">{quarterLabel(point.quarter)}</td>
													<td class="tabular pr-6 text-right">{shares(point.shares)}</td>
													<td class="tabular text-right">{money(point.value)}</td>
												</tr>
											{/each}
										</tbody>
									</table>
								{/if}
							</Table.Cell>
						</Table.Row>
					{/if}
				{:else}
					<Table.Row>
						<Table.Cell colspan={8} class="py-6 text-center text-muted-foreground">
							{loading ? 'Loading…' : 'No positions match.'}
						</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</Table.Root>
	</div>

	{#if page && page.total > PAGE}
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
				{integer(offset + 1)}–{integer(Math.min(offset + PAGE, page.total))} of {integer(
					page.total
				)}
			</span>
			<button
				type="button"
				class={button}
				disabled={offset + PAGE >= page.total}
				onclick={() => (offset += PAGE)}
			>
				Next
			</button>
		</div>
	{/if}
</div>
