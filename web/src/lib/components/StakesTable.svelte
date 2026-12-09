<script lang="ts">
	/** Schedules 13D and 13G, paged on the server, with filters and CSV: a company's 5% holders
	 * (UI-2), a holder's stakes, or everyone's (the feed and the activist screener, UI-6, UI-7).
	 * A row with earlier filings in its chain opens the holder's history in that company. */
	import { api, unwrap } from '#lib/api/client.js';
	import type { Stake, StakeQuery } from '#lib/api/types.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import { day, integer, shares as sharesText } from '#lib/format.js';
	import {
		CONFIDENCE,
		changeText,
		holderName,
		isNew,
		percentText,
		scheduleLabel,
		type StakeFilters
	} from '#lib/stakes.js';

	type Sort = NonNullable<StakeQuery['sort']>;

	let {
		issuer,
		holder,
		filters = $bindable({}),
		sort = $bindable('public_date'),
		showIssuer = true,
		showHolder = true,
		showPurpose = false,
		wide = false,
		pageSize = 50,
		empty = 'No 13D or 13G filings'
	}: {
		issuer?: string;
		holder?: string;
		filters?: StakeFilters;
		sort?: Sort;
		showIssuer?: boolean;
		showHolder?: boolean;
		/** The start of Item 4 (a 13D's purpose) under each row. */
		showPurpose?: boolean;
		/** Filters for every filing: schedule, kind, dates and a minimum stake. */
		wide?: boolean;
		pageSize?: number;
		empty?: string;
	} = $props();

	let descending = $state(true);
	let offset = $state(0);
	let items = $state<Stake[] | null>(null);
	let total = $state(0);
	let error = $state('');
	/** Chains opened, by key: their filings, oldest first. */
	let history = $state<Record<string, Stake[] | 'loading'>>({});

	const scope = $derived({
		...(issuer ? { issuer } : {}),
		...(holder ? { holder } : {})
	});

	let request = 0;
	$effect(() => {
		const mine = ++request;
		const query: StakeQuery = {
			...scope,
			...filters,
			sort,
			order: descending ? 'desc' : 'asc',
			offset,
			limit: pageSize
		};
		error = '';
		api
			.GET('/api/stakes', { params: { query } })
			.then(unwrap)
			.then((page) => {
				if (mine !== request) return;
				items = page.items;
				total = page.total;
			})
			.catch((e: unknown) => {
				if (mine === request) error = e instanceof Error ? e.message : String(e);
			});
	});

	function set<K extends keyof StakeFilters>(key: K, value: StakeFilters[K] | '') {
		const next = { ...filters };
		if (value === '' || value === undefined || value === null || value === false) delete next[key];
		else next[key] = value;
		filters = next;
		offset = 0;
	}

	function sortBy(id: Sort) {
		if (id === sort) descending = !descending;
		else {
			sort = id;
			descending = true;
		}
		offset = 0;
	}

	async function toggle(row: Stake) {
		const key = row.chain_key;
		if (history[key]) {
			const rest = { ...history };
			delete rest[key];
			history = rest;
			return;
		}
		history = { ...history, [key]: 'loading' };
		try {
			const page = unwrap(
				await api.GET('/api/stakes', {
					params: { query: { chain: key, order: 'asc', limit: 200 } }
				})
			);
			history = { ...history, [key]: page.items };
		} catch {
			const rest = { ...history };
			delete rest[key];
			history = rest;
		}
	}

	const csvHref = $derived.by(() => {
		const pairs = Object.entries({ ...scope, ...filters, sort, order: descending ? 'desc' : 'asc' })
			.filter(([, v]) => v !== undefined && v !== null)
			.map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`);
		return `/api/stakes.csv?${pairs.join('&')}`;
	});

	const select =
		'h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50';
	const columns = $derived(3 + (showIssuer ? 1 : 0) + (showHolder ? 1 : 0) + 1);
</script>

{#snippet sortHead(id: Sort, label: string, cls = '', title = '')}
	<Table.Head class={cls} {title}>
		<button
			type="button"
			class="inline-flex items-center gap-1 hover:text-foreground"
			onclick={() => sortBy(id)}
			aria-label="Sort by {label}"
		>
			{label}
			{#if sort === id}<span aria-hidden="true">{descending ? '↓' : '↑'}</span>{/if}
		</button>
	</Table.Head>
{/snippet}

{#snippet badge(row: Stake)}
	<span
		class="rounded px-1.5 py-0.5 text-xs font-medium {row.schedule === '13D'
			? 'bg-sell/15 text-sell'
			: 'bg-muted'}"
		title={row.schedule === '13D'
			? 'Schedule 13D: the holder may seek to influence control'
			: 'Schedule 13G: a passive holder'}
	>
		{scheduleLabel(row)}
	</span>
	{#if row.seq > 1 && row.prev_schedule === '13G' && row.schedule === '13D'}
		<span
			class="ml-1 rounded bg-sell/15 px-1 text-xs text-sell"
			title="This holder filed 13Gs before: it no longer says it is passive"
		>
			from 13G
		</span>
	{/if}
{/snippet}

{#snippet stakeCell(row: Stake)}
	<span class={row.confidence === 'high' ? '' : 'text-estimate'} title={CONFIDENCE[row.confidence]}>
		{percentText(row.percent)}{row.confidence === 'high' ? '' : ' ≈'}
	</span>
	<div class="text-xs text-muted-foreground">
		{row.shares === null ? '' : `${sharesText(row.shares)} sh`}
	</div>
{/snippet}

{#snippet filedSmall(row: Stake)}
	<span class="tabular text-muted-foreground">filed {day(row.public_date)}</span>
{/snippet}

{#snippet who(row: Stake)}
	{#if row.holder}
		<a href="/holder/{row.holder.cik}" class="hover:underline">{row.holder.name}</a>
	{:else}
		{holderName(row)}
	{/if}
{/snippet}

<div class="space-y-3">
	<div class="flex flex-wrap items-center gap-2 text-sm">
		<select
			class={select}
			aria-label="Schedule"
			value={filters.schedule ?? ''}
			onchange={(e) => set('schedule', e.currentTarget.value as StakeFilters['schedule'])}
		>
			<option value="">13D and 13G</option>
			<option value="13D">13D (may seek control)</option>
			<option value="13G">13G (passive)</option>
		</select>
		{#if wide}
			<select
				class={select}
				aria-label="Which filings"
				value={filters.kind ?? 'all'}
				onchange={(e) => set('kind', e.currentTarget.value as StakeFilters['kind'])}
			>
				<option value="all">Every filing</option>
				<option value="new">A holder's first about a company</option>
				<option value="activist">New 13D, or 13G to 13D</option>
			</select>
			<select
				class={select}
				aria-label="Minimum stake"
				value={String(filters.min_percent ?? '')}
				onchange={(e) =>
					set('min_percent', e.currentTarget.value ? Number(e.currentTarget.value) : '')}
			>
				<option value="">Any stake</option>
				<option value="5">5%+</option>
				<option value="10">10%+</option>
				<option value="20">20%+</option>
			</select>
			<label class="flex items-center gap-1.5" title="Filed on or after (the public date)">
				<span class="text-xs text-muted-foreground">Filed since</span>
				<input
					type="date"
					class={select}
					value={filters.since ?? ''}
					onchange={(e) => set('since', e.currentTarget.value)}
				/>
			</label>
		{/if}
		<label
			class="flex items-center gap-1.5"
			title="Leave out older text filings whose numbers were only partly read"
		>
			<input
				type="checkbox"
				checked={filters.confidence === 'high'}
				onchange={(e) => set('confidence', e.currentTarget.checked ? 'high' : '')}
			/>
			Sure numbers only
		</label>
		<span class="ml-auto text-muted-foreground">{integer(total)} filings</span>
		<a href={csvHref} class="underline" download>Download CSV</a>
	</div>

	{#if error}
		<p class="text-sm text-destructive" role="alert">Could not load filings: {error}</p>
	{:else if !items}
		<p class="text-sm text-muted-foreground">Loading…</p>
	{:else if items.length === 0}
		<p class="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
			{empty}{Object.keys(filters).some((k) => k !== 'latest' && k !== 'kind')
				? ' match these filters'
				: ''}.
		</p>
	{:else}
		<Table.Root>
			<Table.Header>
				<Table.Row>
					{@render sortHead(
						'public_date',
						'Filed',
						'hidden sm:table-cell',
						'When the filing became public (its EDGAR filing date)'
					)}
					{#if showIssuer}<Table.Head class="min-w-40">Company</Table.Head>{/if}
					{#if showHolder}
						<Table.Head class="{showIssuer ? 'hidden sm:table-cell' : ''} min-w-40">
							Holder
						</Table.Head>
					{/if}
					<Table.Head class="hidden sm:table-cell">Schedule</Table.Head>
					{@render sortHead(
						'percent',
						'Stake',
						'text-right',
						'Percent of the class, as reported; the largest any reporting person in the group reports'
					)}
					{@render sortHead(
						'change',
						'Change',
						'hidden text-right sm:table-cell',
						"From the holder's previous filing about the company, in percentage points"
					)}
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each items as row (row.accession)}
					{@const opened = history[row.chain_key]}
					<Table.Row class="align-top">
						<Table.Cell class="tabular hidden whitespace-nowrap sm:table-cell">
							{#if row.url}
								<a href={row.url} target="_blank" rel="noopener noreferrer" class="hover:underline">
									{day(row.public_date)}
								</a>
							{:else}
								{day(row.public_date)}
							{/if}
							{#if row.event_date && row.event_date !== row.public_date}
								<div
									class="text-xs text-muted-foreground"
									title="The event that required the filing"
								>
									event {day(row.event_date)}
								</div>
							{/if}
						</Table.Cell>
						{#if showIssuer}
							<Table.Cell class="whitespace-normal">
								<a href="/company/{row.issuer.cik}" class="hover:underline">{row.issuer.name}</a>
								{#if row.issuer.ticker}
									<span class="text-xs text-muted-foreground">{row.issuer.ticker}</span>
								{/if}
								{#if showHolder}
									<div class="text-xs sm:hidden">{@render who(row)}</div>
								{/if}
								<div class="text-xs sm:hidden">{@render badge(row)} {@render filedSmall(row)}</div>
							</Table.Cell>
						{/if}
						{#if showHolder}
							<Table.Cell class="{showIssuer ? 'hidden sm:table-cell' : ''} whitespace-normal">
								{@render who(row)}
								{#if row.persons > 1}
									<span class="text-xs text-muted-foreground">+{row.persons - 1} in the group</span>
								{/if}
								{#if !showIssuer}
									<div class="text-xs sm:hidden">
										{@render badge(row)}
										{@render filedSmall(row)}
									</div>
								{/if}
							</Table.Cell>
						{/if}
						<Table.Cell class="hidden whitespace-nowrap sm:table-cell">
							{@render badge(row)}
						</Table.Cell>
						<Table.Cell class="tabular text-right whitespace-nowrap">
							{@render stakeCell(row)}
							<div class="text-xs text-muted-foreground sm:hidden">{changeText(row)}</div>
						</Table.Cell>
						<Table.Cell class="tabular hidden text-right whitespace-nowrap sm:table-cell">
							<span
								class={isNew(row)
									? 'text-buy'
									: row.percent !== null && row.prev_percent !== null
										? row.percent > row.prev_percent
											? 'text-buy'
											: row.percent < row.prev_percent
												? 'text-sell'
												: ''
										: ''}
								title={row.prev_date
									? `${percentText(row.prev_percent)} on ${day(row.prev_date)}`
									: isNew(row)
										? "The holder's first filing about this company"
										: 'Earlier filings by this holder about the company are not loaded'}
							>
								{changeText(row)}
							</span>
							{#if row.chain_length > 1}
								<button
									type="button"
									class="block w-full text-right text-xs text-muted-foreground underline"
									onclick={() => toggle(row)}
									aria-expanded={!!opened}
								>
									{opened ? 'hide' : `history (${row.chain_length})`}
								</button>
							{/if}
						</Table.Cell>
					</Table.Row>
					{#if row.chain_length > 1}
						<Table.Row class="sm:hidden">
							<Table.Cell colspan={columns} class="py-1 text-right">
								<button
									type="button"
									class="text-xs text-muted-foreground underline"
									onclick={() => toggle(row)}
									aria-expanded={!!opened}
								>
									{opened ? 'hide history' : `history (${row.chain_length} filings)`}
								</button>
							</Table.Cell>
						</Table.Row>
					{/if}
					{#if showPurpose && row.purpose}
						<Table.Row>
							<Table.Cell
								colspan={columns}
								class="pt-0 text-xs whitespace-normal text-muted-foreground"
							>
								<span class="font-medium text-foreground">Purpose:</span>
								{row.purpose}
							</Table.Cell>
						</Table.Row>
					{/if}
					{#if opened}
						<Table.Row class="bg-muted/40 hover:bg-muted/40">
							<Table.Cell colspan={columns} class="whitespace-normal">
								{#if opened === 'loading'}
									<p class="text-xs text-muted-foreground">Loading…</p>
								{:else}
									<p class="mb-1 text-xs text-muted-foreground">
										{holderName(row)} in {row.issuer.name}, oldest first:
									</p>
									<ol class="space-y-1 text-xs">
										{#each opened as h (h.accession)}
											<li class="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
												<span class="tabular w-24">
													{#if h.url}
														<a
															href={h.url}
															target="_blank"
															rel="noopener noreferrer"
															class="underline"
														>
															{day(h.public_date)}
														</a>
													{:else}{day(h.public_date)}{/if}
												</span>
												<span class="w-28">{@render badge(h)}</span>
												<span class="tabular w-28 text-right">{@render stakeCell(h)}</span>
												<span class="tabular text-muted-foreground">{changeText(h)}</span>
											</li>
										{/each}
									</ol>
								{/if}
							</Table.Cell>
						</Table.Row>
					{/if}
				{/each}
			</Table.Body>
		</Table.Root>
		{#if total > pageSize}
			<div class="flex items-center gap-3 text-sm">
				<button
					type="button"
					class="underline disabled:no-underline disabled:opacity-50"
					disabled={offset === 0}
					onclick={() => (offset = Math.max(0, offset - pageSize))}
				>
					Previous
				</button>
				<span class="text-muted-foreground">
					{integer(offset + 1)}–{integer(Math.min(offset + pageSize, total))} of {integer(total)}
				</span>
				<button
					type="button"
					class="underline disabled:no-underline disabled:opacity-50"
					disabled={offset + pageSize >= total}
					onclick={() => (offset += pageSize)}
				>
					Next
				</button>
			</div>
		{/if}
	{/if}
</div>
