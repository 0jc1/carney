<script lang="ts">
	/** A company's institutional ownership from 13F reports (UI-2): holders by quarter for each
	 * of its securities, and the holders of a chosen quarter with their changes (13F-5). */
	import { api, unwrap } from '#lib/api/client.js';
	import type {
		HoldersPage,
		HoldersQuery,
		IssuerOwnership,
		OwnershipQuarter
	} from '#lib/api/types.js';
	import ColumnChart from '#lib/components/ColumnChart.svelte';
	import DataTable from '#lib/components/DataTable.svelte';
	import type { Column } from '#lib/components/data-table.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import {
		CHANGE_LABELS,
		integer,
		money,
		moneyExact,
		percent,
		quarterLabel,
		shares,
		signedPercent
	} from '#lib/format.js';

	type Sort = NonNullable<HoldersQuery['sort']>;
	type Kind = NonNullable<HoldersQuery['kind']>;

	let { cik, ticker }: { cik: string; ticker: string | null } = $props();

	const PAGE = 50;
	let kind = $state<Kind>('SH');
	let ownership = $state<IssuerOwnership | null>(null);
	let error = $state('');
	let key = $state('');
	let quarter = $state('');

	$effect(() => {
		const chosenKind = kind;
		ownership = null;
		error = '';
		api
			.GET('/api/issuers/{cik}/ownership', {
				params: { path: { cik }, query: { kind: chosenKind } }
			})
			.then(unwrap)
			.then((found) => {
				ownership = found;
				const latest: Record<string, OwnershipQuarter> = {};
				for (const row of found.quarters) latest[row.position_key] = row;
				// The security with the most value in its latest quarter, its ticker's if equal.
				const ranked = Object.values(latest).sort(
					(a, b) => Number(b.ticker === ticker) - Number(a.ticker === ticker) || b.value - a.value
				);
				key = ranked[0]?.position_key ?? '';
				quarter = '';
			})
			.catch((e: unknown) => (error = e instanceof Error ? e.message : String(e)));
	});

	/** The company's securities, each with its quarters (oldest first). */
	const securities = $derived.by(() => {
		const found: Record<string, OwnershipQuarter[]> = {};
		for (const row of ownership?.quarters ?? []) {
			(found[row.position_key] ??= []).push(row);
		}
		return found;
	});
	const rows = $derived(securities[key] ?? []);
	const RECENT = 12;
	let allQuarters = $state(false);
	const shown = $derived(rows.slice(-RECENT));
	const current = $derived(rows.find((r) => r.quarter === quarter) ?? defaultQuarter(rows));

	function defaultQuarter(list: OwnershipQuarter[]): OwnershipQuarter | null {
		const complete = ownership?.latest_complete;
		const done = complete ? list.filter((r) => r.quarter <= complete) : list;
		return done.at(-1) ?? list.at(-1) ?? null;
	}

	function incomplete(q: string): boolean {
		return !!ownership?.latest_complete && q > ownership.latest_complete;
	}

	function securityLabel(rows: OwnershipQuarter[]): string {
		const last = rows.at(-1);
		if (!last) return '';
		return last.ticker
			? `${last.ticker} (${last.name ?? ''})`
			: `${last.name ?? ''} · ${last.cusip}`;
	}

	function shareChange(r: OwnershipQuarter): number | null {
		return r.prev_shares > 0 ? r.shares / r.prev_shares - 1 : null;
	}

	const columns: Column<OwnershipQuarter>[] = [
		{ id: 'quarter', label: 'Quarter', value: (r) => r.quarter, cell: quarterCell },
		{
			id: 'managers',
			label: 'Managers reporting',
			value: (r) => ownership?.managers[r.quarter] ?? null,
			cell: managersCell,
			align: 'right'
		},
		{ id: 'holders', label: 'Holders', value: (r) => r.holders, cell: holdersCell, align: 'right' },
		{ id: 'new', label: 'New', value: (r) => r.new_holders, cell: newCell, align: 'right' },
		{
			id: 'sold_out',
			label: 'Sold out',
			value: (r) => r.sold_out,
			cell: soldOutCell,
			align: 'right'
		},
		{ id: 'shares', label: 'Shares', value: (r) => r.shares, cell: sharesCell, align: 'right' },
		{
			id: 'shares_change',
			label: 'Δ shares',
			value: shareChange,
			cell: shareChangeCell,
			align: 'right'
		},
		{ id: 'value', label: 'Value', value: (r) => r.value, cell: valueCell, align: 'right' },
		{
			id: 'net',
			label: 'Net bought',
			value: (r) => r.bought - r.sold,
			cell: netCell,
			align: 'right'
		}
	];

	// --- the chosen quarter's holders -------------------------------------------------------
	let change = $state('');
	let q = $state('');
	let sort = $state<Sort>('value');
	let descending = $state(true);
	let offset = $state(0);
	let holders = $state<HoldersPage | null>(null);
	let holdersError = $state('');
	let loading = $state(false);
	let request = 0;

	const query = $derived<HoldersQuery | null>(
		current
			? {
					key: current.position_key,
					quarter: current.quarter,
					kind,
					change: change ? [change] : null,
					q: q.trim() || null,
					sort,
					order: descending ? 'desc' : 'asc'
				}
			: null
	);

	$effect(() => {
		if (!query) return;
		const params = { ...query, offset, limit: PAGE };
		const mine = ++request;
		loading = true;
		api
			.GET('/api/issuers/{cik}/holders', { params: { path: { cik }, query: params } })
			.then(unwrap)
			.then((found) => {
				if (mine !== request) return;
				holders = found;
				holdersError = '';
			})
			.catch((e: unknown) => {
				if (mine === request) holdersError = e instanceof Error ? e.message : String(e);
			})
			.finally(() => {
				if (mine === request) loading = false;
			});
	});

	const csvHref = $derived.by(() => {
		if (!query) return '';
		const pairs: string[] = [];
		for (const [name, value] of Object.entries(query)) {
			if (value === null || value === undefined) continue;
			for (const v of Array.isArray(value) ? value : [value])
				pairs.push(`${encodeURIComponent(name)}=${encodeURIComponent(String(v))}`);
		}
		return `/api/issuers/${cik}/holders.csv?${pairs.join('&')}`;
	});

	function sortBy(column: Sort) {
		if (sort === column) descending = !descending;
		else {
			sort = column;
			descending = column !== 'name';
		}
		offset = 0;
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

{#snippet quarterCell(r: OwnershipQuarter)}
	<button
		type="button"
		class="underline"
		onclick={() => {
			quarter = r.quarter;
			offset = 0;
		}}
	>
		{quarterLabel(r.quarter)}
	</button>
	{#if incomplete(r.quarter)}<span class="text-xs text-estimate"> still being filed</span>{/if}
{/snippet}
{#snippet managersCell(r: OwnershipQuarter)}{integer(ownership?.managers[r.quarter])}{/snippet}
{#snippet holdersCell(r: OwnershipQuarter)}{integer(r.holders)}{/snippet}
{#snippet newCell(r: OwnershipQuarter)}{integer(r.new_holders)}{/snippet}
{#snippet soldOutCell(r: OwnershipQuarter)}{integer(r.sold_out)}{/snippet}
{#snippet sharesCell(r: OwnershipQuarter)}{shares(r.shares)}{/snippet}
{#snippet shareChangeCell(r: OwnershipQuarter)}<span
		title="Against the shares held the quarter before by managers that reported both quarters, after splits"
	>
		{signedPercent(shareChange(r))}
	</span>{/snippet}
{#snippet valueCell(r: OwnershipQuarter)}<span title={moneyExact(r.value)}>
		{money(r.value)}
	</span>{/snippet}
{#snippet netCell(r: OwnershipQuarter)}
	<span class={r.bought > r.sold ? 'text-buy' : r.bought < r.sold ? 'text-sell' : ''}>
		{r.bought > r.sold ? '+' : ''}{money(r.bought - r.sold)}
	</span>
{/snippet}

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

<div class="space-y-4">
	<div class="flex flex-wrap items-center gap-2 text-sm">
		{#if Object.keys(securities).length > 1}
			<select
				class={control}
				bind:value={key}
				onchange={() => {
					quarter = '';
					offset = 0;
				}}
				aria-label="Security"
			>
				{#each Object.entries(securities) as [k, list] (k)}
					<option value={k}>{securityLabel(list)}</option>
				{/each}
			</select>
		{/if}
		<select class={control} bind:value={kind} aria-label="Which positions">
			<option value="SH">Shares</option>
			<option value="PRN">Principal (bonds)</option>
			<option value="CALL">Calls</option>
			<option value="PUT">Puts</option>
		</select>
	</div>

	{#if error}
		<p class="text-sm text-destructive" role="alert">Could not load: {error}</p>
	{:else if !ownership}
		<p class="text-sm text-muted-foreground">Loading…</p>
	{:else if !rows.length}
		<p class="text-sm text-muted-foreground">
			No 13F manager reports holding {kind === 'SH' ? 'shares of this company' : 'these'}.
		</p>
	{:else}
		<div class="grid gap-6 lg:grid-cols-2">
			<div class="space-y-2">
				<h3 class="text-sm font-medium">Holders by quarter</h3>
				<ColumnChart
					label="13F holders by quarter"
					points={shown.map((r) => ({
						label: quarterLabel(r.quarter),
						value: r.holders,
						detail: `${money(r.value)} held${incomplete(r.quarter) ? ', still being filed' : ''}`
					}))}
					format={integer}
				/>
			</div>
			{#if current}
				<div class="grid grid-cols-2 gap-3 self-start">
					<div class="rounded-lg border p-3">
						<div class="text-xs text-muted-foreground">
							Holders, {quarterLabel(current.quarter)}
						</div>
						<div class="tabular text-lg font-semibold">{integer(current.holders)}</div>
						<div class="text-xs text-muted-foreground">
							{integer(current.new_holders)} new · {integer(current.sold_out)} sold out
						</div>
					</div>
					<div class="rounded-lg border p-3">
						<div class="text-xs text-muted-foreground">Value held</div>
						<div class="tabular text-lg font-semibold" title={moneyExact(current.value)}>
							{money(current.value)}
						</div>
						<div class="text-xs text-muted-foreground">{shares(current.shares)} shares</div>
					</div>
					<div class="rounded-lg border p-3">
						<div class="text-xs text-muted-foreground">Holders adding · reducing</div>
						<div class="tabular text-lg font-semibold">
							{integer(current.added)} · {integer(current.reduced)}
						</div>
						<div class="text-xs text-muted-foreground">
							{integer(current.unchanged)} unchanged
						</div>
					</div>
					<div
						class="rounded-lg border p-3"
						title="Bought minus sold, at each manager’s implied price"
					>
						<div class="text-xs text-muted-foreground">Net bought</div>
						<div
							class="tabular text-lg font-semibold {current.bought > current.sold
								? 'text-buy'
								: current.bought < current.sold
									? 'text-sell'
									: ''}"
						>
							{current.bought > current.sold ? '+' : ''}{money(current.bought - current.sold)}
						</div>
						<div class="text-xs text-muted-foreground">
							{integer(current.first_report)} reporting for the first time
						</div>
					</div>
				</div>
			{/if}
		</div>

		{#if current && incomplete(current.quarter)}
			<p class="text-sm text-estimate" role="status">
				{quarterLabel(current.quarter)} is still being filed (13F reports are due 45 days after the quarter’s
				end): its numbers will change.
			</p>
		{/if}

		<DataTable
			rows={allQuarters ? rows : shown}
			{columns}
			filename="carney-{ticker ?? cik}-13f-ownership.csv"
			sort={{ id: 'quarter', descending: true }}
		/>
		<p class="text-xs text-muted-foreground">
			{#if rows.length > RECENT}
				<button type="button" class="underline" onclick={() => (allQuarters = !allQuarters)}>
					{allQuarters ? `Show the last ${RECENT} quarters` : `Show all ${rows.length} quarters`}
				</button>
				·
			{/if}
			Quarters are periods of report; reports are public up to 45 days later. Older quarters count only
			the managers whose reports are loaded (“Managers reporting”). Sold out and net bought count managers
			that reported both quarters.
		</p>

		{#if current}
			<div class="space-y-3">
				<h3 class="text-sm font-medium">Holders, {quarterLabel(current.quarter)}</h3>
				<div class="flex flex-wrap items-center gap-2 text-sm">
					<select
						class={control}
						bind:value={change}
						onchange={() => (offset = 0)}
						aria-label="Change"
					>
						<option value="">Any change</option>
						{#each Object.entries(CHANGE_LABELS) as [value, c] (value)}
							<option {value}>{c.label}</option>
						{/each}
					</select>
					<input
						type="search"
						class="{control} w-56"
						placeholder="Manager name"
						bind:value={q}
						oninput={() => (offset = 0)}
					/>
					<span class="text-muted-foreground">
						{holders ? `${integer(holders.total)} managers` : ''}{loading ? ' · loading…' : ''}
					</span>
					<a href={csvHref} class="ml-auto underline" download>Download CSV</a>
				</div>

				{#if holdersError}
					<p class="text-sm text-destructive" role="alert">Could not load: {holdersError}</p>
				{/if}

				<div class={loading && holders ? 'opacity-60 transition-opacity' : ''}>
					<Table.Root>
						<Table.Header>
							<Table.Row>
								{@render head('Manager', 'name')}
								{@render head('Shares', 'shares', true)}
								{@render head('Value', 'value', true)}
								{@render head(
									'Weight',
									'weight',
									true,
									'Share of the manager’s long value (shares and principal)'
								)}
								<Table.Head>Change</Table.Head>
								{@render head(
									'Δ shares',
									'change_shares',
									true,
									'Change in shares from the quarter before, after splits'
								)}
								{@render head('Δ %', 'change_pct', true)}
								{@render head(
									holders ? `${quarterLabel(holders.previous)} value` : 'Previous value',
									'prev_value',
									true
								)}
							</Table.Row>
						</Table.Header>
						<Table.Body>
							{#each holders?.items ?? [] as h (h.manager.id)}
								<Table.Row>
									<Table.Cell class="max-w-xs whitespace-normal">
										<a href="/fund/{h.manager.cik}" class="hover:underline">{h.manager.name}</a>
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
							{:else}
								<Table.Row>
									<Table.Cell colspan={8} class="py-6 text-center text-muted-foreground">
										{loading ? 'Loading…' : 'No holders match.'}
									</Table.Cell>
								</Table.Row>
							{/each}
						</Table.Body>
					</Table.Root>
				</div>

				{#if holders && holders.total > PAGE}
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
							{integer(offset + 1)}–{integer(Math.min(offset + PAGE, holders.total))} of {integer(
								holders.total
							)}
						</span>
						<button
							type="button"
							class={button}
							disabled={offset + PAGE >= holders.total}
							onclick={() => (offset += PAGE)}
						>
							Next
						</button>
					</div>
				{/if}
			</div>
		{/if}
	{/if}
</div>
