<script lang="ts">
	/** Form 144 notices of proposed sales, paged on the server, with filters and CSV: a company's
	 * notices (UI-2), an insider's, or everyone's (the feed and the "no Form 4 yet" screener, UI-6,
	 * UI-7). A row opens the Form 4 sales matched to it. */
	import { api, unwrap } from '#lib/api/client.js';
	import type { Notice, NoticeDetail, NoticeQuery } from '#lib/api/types.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import { day, integer, money, moneyExact, price, shares as sharesText } from '#lib/format.js';
	import { STATUS, sellerName, type NoticeFilters } from '#lib/notices.js';

	type Sort = NonNullable<NoticeQuery['sort']>;

	let {
		issuer,
		seller,
		filters = $bindable({}),
		sort = $bindable('public_date'),
		showIssuer = true,
		showSeller = true,
		wide = false,
		pageSize = 50,
		empty = 'No Form 144 notices'
	}: {
		issuer?: string;
		seller?: string;
		filters?: NoticeFilters;
		sort?: Sort;
		showIssuer?: boolean;
		showSeller?: boolean;
		/** Filters for every notice: value, age and dates. */
		wide?: boolean;
		pageSize?: number;
		empty?: string;
	} = $props();

	let descending = $state(true);
	let offset = $state(0);
	let items = $state<Notice[] | null>(null);
	let total = $state(0);
	let error = $state('');
	/** Notices opened, by accession: their matched sales. */
	let opened = $state<Record<string, NoticeDetail | 'loading'>>({});

	const scope = $derived({
		...(issuer ? { issuer } : {}),
		...(seller ? { seller } : {})
	});

	let request = 0;
	$effect(() => {
		const mine = ++request;
		const query: NoticeQuery = {
			...scope,
			...filters,
			sort,
			order: descending ? 'desc' : 'asc',
			offset,
			limit: pageSize
		};
		error = '';
		api
			.GET('/api/notices', { params: { query } })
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

	function set<K extends keyof NoticeFilters>(key: K, value: NoticeFilters[K] | '') {
		const next = { ...filters };
		if (value === '' || value === undefined || value === null) delete next[key];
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

	function close(accession: string) {
		const rest = { ...opened };
		delete rest[accession];
		opened = rest;
	}

	async function toggle(row: Notice) {
		if (opened[row.accession]) return close(row.accession);
		opened = { ...opened, [row.accession]: 'loading' };
		try {
			const detail = unwrap(
				await api.GET('/api/notices/{accession}', {
					params: { path: { accession: row.accession } }
				})
			);
			opened = { ...opened, [row.accession]: detail };
		} catch {
			close(row.accession);
		}
	}

	const csvHref = $derived.by(() => {
		const pairs = Object.entries({ ...scope, ...filters, sort, order: descending ? 'desc' : 'asc' })
			.filter(([, v]) => v !== undefined && v !== null)
			.map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`);
		return `/api/notices.csv?${pairs.join('&')}`;
	});

	const select =
		'h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50';
	const columns = $derived(3 + (showIssuer ? 1 : 0) + (showSeller ? 1 : 0) + 1);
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

{#snippet status(row: Notice)}
	{@const s = STATUS[row.status]}
	<span class="rounded px-1.5 py-0.5 text-xs font-medium whitespace-nowrap {s.cls}" title={s.title}>
		{s.label}
	</span>
{/snippet}

{#snippet who(row: Notice)}
	{#if row.seller}
		<a href="/insider/{row.seller.cik}" class="hover:underline">{sellerName(row)}</a>
	{:else}
		{sellerName(row)}
	{/if}
	{#if row.relationships.length}
		<span class="text-xs text-muted-foreground">{row.relationships.join(', ')}</span>
	{/if}
{/snippet}

<div class="space-y-3">
	<div class="flex flex-wrap items-center gap-2 text-sm">
		<select
			class={select}
			aria-label="Whether a sale followed"
			value={filters.status ?? ''}
			onchange={(e) => set('status', e.currentTarget.value as NoticeFilters['status'])}
		>
			<option value="">Every notice</option>
			<option value="unmatched">No Form 4 sale</option>
			<option value="open">No Form 4 yet, window open</option>
			<option value="partial">Partly sold</option>
			<option value="matched">Sold</option>
			<option value="expired">No sale in the window</option>
		</select>
		{#if wide}
			<select
				class={select}
				aria-label="Minimum value"
				value={String(filters.min_value ?? '')}
				onchange={(e) =>
					set('min_value', e.currentTarget.value ? Number(e.currentTarget.value) : '')}
			>
				<option value="">Any value</option>
				<option value="100000">$100K+</option>
				<option value="1000000">$1M+</option>
				<option value="10000000">$10M+</option>
			</select>
			<select
				class={select}
				aria-label="Filed at least"
				title="Form 4s are due two business days after a sale, so a notice a few days old with no Form 4 says the sale has not happened yet"
				value={String(filters.min_age_days ?? '')}
				onchange={(e) =>
					set('min_age_days', e.currentTarget.value ? Number(e.currentTarget.value) : '')}
			>
				<option value="">Filed any time</option>
				<option value="5">5+ days ago</option>
				<option value="10">10+ days ago</option>
				<option value="30">30+ days ago</option>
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
		<span class="ml-auto text-muted-foreground">
			{integer(total)} notice{total === 1 ? '' : 's'}
		</span>
		<a href={csvHref} class="underline" download>Download CSV</a>
	</div>

	{#if error}
		<p class="text-sm text-destructive" role="alert">Could not load notices: {error}</p>
	{:else if !items}
		<p class="text-sm text-muted-foreground">Loading…</p>
	{:else if items.length === 0}
		<p class="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
			{empty}{Object.keys(filters).length ? ' match these filters' : ''}.
		</p>
	{:else}
		<Table.Root>
			<Table.Header>
				<Table.Row>
					{@render sortHead(
						'public_date',
						'Filed',
						'hidden sm:table-cell',
						'When the notice became public (its EDGAR filing date)'
					)}
					{#if showIssuer}<Table.Head class="min-w-40">Company</Table.Head>{/if}
					{#if showSeller}
						<Table.Head class="{showIssuer ? 'hidden sm:table-cell' : ''} min-w-40">
							Seller
						</Table.Head>
					{/if}
					<Table.Head
						class="hidden sm:table-cell"
						title="The approximate date of sale the notice gives"
					>
						Sale date
					</Table.Head>
					{@render sortHead(
						'value',
						'To sell',
						'text-right',
						'Aggregate market value and shares to be sold, as filed'
					)}
					<Table.Head
						class="text-right"
						title="Whether the seller's Form 4s show open-market sales in the three months after the notice"
					>
						Form 4
					</Table.Head>
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each items as row (row.accession)}
					{@const open = opened[row.accession]}
					<Table.Row class="align-top">
						<Table.Cell class="tabular hidden whitespace-nowrap sm:table-cell">
							{#if row.url}
								<a href={row.url} target="_blank" rel="noopener noreferrer" class="hover:underline">
									{day(row.public_date)}
								</a>
							{:else}
								{day(row.public_date)}
							{/if}
							{#if row.form_type.endsWith('/A')}
								<div class="text-xs text-muted-foreground">amended</div>
							{/if}
						</Table.Cell>
						{#if showIssuer}
							<Table.Cell class="whitespace-normal">
								<a href="/company/{row.issuer.cik}" class="hover:underline">{row.issuer.name}</a>
								{#if row.issuer.ticker}
									<span class="text-xs text-muted-foreground">{row.issuer.ticker}</span>
								{/if}
								{#if showSeller}
									<div class="text-xs sm:hidden">{@render who(row)}</div>
								{/if}
								<div class="tabular text-xs text-muted-foreground sm:hidden">
									filed {day(row.public_date)}
								</div>
							</Table.Cell>
						{/if}
						{#if showSeller}
							<Table.Cell class="{showIssuer ? 'hidden sm:table-cell' : ''} whitespace-normal">
								{@render who(row)}
								{#if row.plan_adoption_date}
									<div
										class="text-xs text-muted-foreground"
										title="The notice says the sale is under a Rule 10b5-1 plan adopted then"
									>
										10b5-1 plan of {day(row.plan_adoption_date)}
									</div>
								{/if}
								{#if !showIssuer}
									<div class="tabular text-xs text-muted-foreground sm:hidden">
										filed {day(row.public_date)}
									</div>
								{/if}
							</Table.Cell>
						{/if}
						<Table.Cell class="tabular hidden whitespace-nowrap sm:table-cell">
							{day(row.approx_sale_date)}
							{#if row.broker}
								<div class="max-w-40 truncate text-xs text-muted-foreground" title={row.broker}>
									{row.broker}
								</div>
							{/if}
						</Table.Cell>
						<Table.Cell class="tabular text-right whitespace-nowrap">
							<span title={moneyExact(row.value)}>{money(row.value)}</span>
							<div class="text-xs text-muted-foreground">
								{row.shares === null ? '' : `${sharesText(row.shares)} sh`}
							</div>
						</Table.Cell>
						<Table.Cell class="text-right whitespace-nowrap">
							{@render status(row)}
							{#if row.sales}
								<button
									type="button"
									class="block w-full text-right text-xs text-muted-foreground underline"
									onclick={() => toggle(row)}
									aria-expanded={!!open}
									title={row.match_method === 'name'
										? 'Matched by name: the seller has no Form 4 here under the notice’s CIK'
										: undefined}
								>
									{open
										? 'hide'
										: `${sharesText(row.matched_shares)} sh in ${row.sales} sale${row.sales === 1 ? '' : 's'}${row.match_method === 'name' ? ' ≈' : ''}`}
								</button>
							{:else if row.status === 'open'}
								<div class="tabular text-xs text-muted-foreground">
									until {day(row.window_end)}
								</div>
							{/if}
						</Table.Cell>
					</Table.Row>
					{#if open}
						<Table.Row class="bg-muted/40 hover:bg-muted/40">
							<Table.Cell colspan={columns} class="whitespace-normal">
								{#if open === 'loading'}
									<p class="text-xs text-muted-foreground">Loading…</p>
								{:else}
									<p class="mb-1 text-xs text-muted-foreground">
										Form 4 sales by {sellerName(row)} counted against this notice (from {day(
											open.window_start
										)} to {day(open.window_end)}):
									</p>
									<ol class="space-y-1 text-xs">
										{#each open.matched_sales as s (s.accession + s.txn_date + s.counted)}
											<li class="tabular flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
												<span class="w-24">sold {day(s.txn_date)}</span>
												<span class="w-36 text-right">
													{sharesText(s.counted)} sh{s.shares !== null && s.shares !== s.counted
														? ` of ${sharesText(s.shares)}`
														: ''}
												</span>
												<span class="w-20 text-right">{price(s.price)}</span>
												{#if s.is_10b5_1}<span class="text-muted-foreground">10b5-1</span>{/if}
												<span class="text-muted-foreground">
													Form 4
													{#if s.url}
														<a
															href={s.url}
															target="_blank"
															rel="noopener noreferrer"
															class="underline"
														>
															filed {day(s.public_date)}
														</a>
													{:else}filed {day(s.public_date)}{/if}
												</span>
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
