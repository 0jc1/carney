<script lang="ts">
	/** A member's trades as they stand, paged on the server, with filters and CSV (UI-5). */
	import { api, unwrap } from '#lib/api/client.js';
	import type { MemberTrade, MemberTradeQuery } from '#lib/api/types.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import { ASSET_CLASSES, OWNERS, TXN_TYPES } from '#lib/congress.js';
	import { day, integer, range, rangeExact } from '#lib/format.js';

	let { member, lateDays }: { member: string; lateDays: number } = $props();

	type Sort = NonNullable<MemberTradeQuery['sort']>;
	const PAGE = 50;

	let filters = $state<MemberTradeQuery>({});
	let sort = $state<Sort>('txn_date');
	let descending = $state(true);
	let offset = $state(0);
	let items = $state<MemberTrade[] | null>(null);
	let total = $state(0);
	let error = $state('');

	let request = 0;
	$effect(() => {
		const mine = ++request;
		const query: MemberTradeQuery = {
			...filters,
			sort,
			order: descending ? 'desc' : 'asc',
			offset,
			limit: PAGE
		};
		error = '';
		api
			.GET('/api/members/{ref}/trades', { params: { path: { ref: member }, query } })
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

	function set<K extends keyof MemberTradeQuery>(key: K, value: MemberTradeQuery[K] | '') {
		const next = { ...filters };
		if (value === '' || value === undefined || value === false) delete next[key];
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

	const csvHref = $derived.by(() => {
		const pairs = Object.entries(filters)
			.filter(([, v]) => v !== undefined && v !== null)
			.map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`);
		return `/api/members/${encodeURIComponent(member)}/trades.csv${pairs.length ? `?${pairs.join('&')}` : ''}`;
	});

	const select =
		'h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50';
	const FLAGS: Record<string, string> = {
		trade_after_filing: 'dated after the report was filed',
		notified_before_trade: 'notified before the trade date'
	};
</script>

{#snippet sortHead(id: Sort, label: string, cls = '')}
	<Table.Head class={cls}>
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

<div class="space-y-3">
	<div class="flex flex-wrap items-center gap-2 text-sm">
		<select
			class={select}
			aria-label="Type"
			value={filters.txn_type ?? ''}
			onchange={(e) => set('txn_type', e.currentTarget.value as MemberTradeQuery['txn_type'])}
		>
			<option value="">All types</option>
			<option value="purchase">Purchases</option>
			<option value="sale">Sales (incl. partial)</option>
			<option value="partial_sale">Partial sales</option>
			<option value="exchange">Exchanges</option>
		</select>
		<select
			class={select}
			aria-label="Owner"
			value={filters.owner ?? ''}
			onchange={(e) => set('owner', e.currentTarget.value as MemberTradeQuery['owner'])}
		>
			<option value="">Any owner</option>
			{#each Object.entries(OWNERS) as [value, label] (value)}
				<option {value}>{label}</option>
			{/each}
		</select>
		<select
			class={select}
			aria-label="Asset class"
			value={filters.asset_class ?? ''}
			onchange={(e) => set('asset_class', e.currentTarget.value as MemberTradeQuery['asset_class'])}
		>
			<option value="">Any asset</option>
			{#each Object.entries(ASSET_CLASSES) as [value, label] (value)}
				<option {value}>{label}</option>
			{/each}
		</select>
		<label class="flex items-center gap-1.5">
			<input
				type="checkbox"
				checked={filters.late ?? false}
				onchange={(e) => set('late', e.currentTarget.checked)}
			/>
			Reported late
		</label>
		<span class="ml-auto text-muted-foreground">{integer(total)} rows</span>
		<a href={csvHref} class="underline" download>Download CSV</a>
	</div>

	{#if error}
		<p class="text-sm text-destructive" role="alert">Could not load trades: {error}</p>
	{:else if !items}
		<p class="text-sm text-muted-foreground">Loading…</p>
	{:else if items.length === 0}
		<p class="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
			No trades{Object.keys(filters).length ? ' match these filters' : ''}.
		</p>
	{:else}
		<Table.Root>
			<Table.Header>
				<Table.Row>
					{@render sortHead('txn_date', 'Traded')}
					<Table.Head class="min-w-36 sm:min-w-56">Asset</Table.Head>
					<Table.Head class="hidden sm:table-cell">Type</Table.Head>
					<Table.Head class="hidden sm:table-cell">Owner</Table.Head>
					{@render sortHead('amount', 'Amount', 'text-right')}
					{@render sortHead('filed_date', 'Reported', 'hidden md:table-cell')}
					{@render sortHead('lag', 'Lag', 'hidden text-right sm:table-cell')}
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each items as row (row.id)}
					<Table.Row class="align-top">
						<Table.Cell class="tabular whitespace-nowrap">
							{day(row.txn_date)}
							<a
								href="/congress/{row.source}/{row.doc_id}"
								class="block text-xs text-muted-foreground underline sm:hidden"
							>
								+{row.lag_days}d{row.late ? ' · late' : ''}
							</a>
						</Table.Cell>
						<Table.Cell class="whitespace-normal">
							<div class="line-clamp-2">
								{#if row.issuer}
									<a href="/company/{row.issuer.cik}" class="hover:underline">{row.asset_text}</a>
								{:else}
									{row.asset_text}
								{/if}
							</div>
							<div class="text-xs text-muted-foreground">
								<span class="sm:hidden">
									{TXN_TYPES[row.txn_type] ?? row.txn_type} · {OWNERS[row.owner] ?? row.owner} ·
								</span>
								{#if row.ticker}{row.ticker} ·{/if}
								{ASSET_CLASSES[row.asset_class] ?? row.asset_class}
								{#if row.method === 'manual'}· entered by hand{/if}
							</div>
							{#each row.flags as flag (flag)}
								<div class="text-xs text-estimate">{FLAGS[flag] ?? flag}</div>
							{/each}
						</Table.Cell>
						<Table.Cell class="hidden whitespace-nowrap sm:table-cell">
							<span
								class="rounded px-1.5 py-0.5 text-xs font-medium {row.txn_type === 'purchase'
									? 'bg-buy/15 text-buy'
									: row.txn_type === 'exchange'
										? 'bg-muted'
										: 'bg-sell/15 text-sell'}"
							>
								{TXN_TYPES[row.txn_type] ?? row.txn_type}
							</span>
						</Table.Cell>
						<Table.Cell class="hidden sm:table-cell">{OWNERS[row.owner] ?? row.owner}</Table.Cell>
						<Table.Cell
							class="tabular text-right whitespace-nowrap text-estimate"
							title={rangeExact(row.amount_low, row.amount_high)}
						>
							{range(row.amount_low, row.amount_high)}
						</Table.Cell>
						<Table.Cell class="tabular hidden whitespace-nowrap md:table-cell">
							<a href="/congress/{row.source}/{row.doc_id}" class="hover:underline">
								{day(row.filed_date)}
							</a>
						</Table.Cell>
						<Table.Cell class="tabular hidden text-right whitespace-nowrap sm:table-cell">
							<a
								href="/congress/{row.source}/{row.doc_id}"
								class="hover:underline md:no-underline"
								title="Reported {day(row.filed_date)}, {row.lag_days} days after the trade"
							>
								{row.lag_days}d
							</a>
							{#if row.late}
								<span
									class="ml-1 rounded bg-sell/15 px-1 text-xs text-sell"
									title="Reported more than {lateDays} days after the trade"
								>
									late
								</span>
							{/if}
						</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</Table.Root>
		{#if total > PAGE}
			<div class="flex items-center gap-3 text-sm">
				<button
					type="button"
					class="underline disabled:no-underline disabled:opacity-50"
					disabled={offset === 0}
					onclick={() => (offset = Math.max(0, offset - PAGE))}
				>
					Previous
				</button>
				<span class="text-muted-foreground">
					{integer(offset + 1)}–{integer(Math.min(offset + PAGE, total))} of {integer(total)}
				</span>
				<button
					type="button"
					class="underline disabled:no-underline disabled:opacity-50"
					disabled={offset + PAGE >= total}
					onclick={() => (offset += PAGE)}
				>
					Next
				</button>
			</div>
		{/if}
	{/if}
</div>
