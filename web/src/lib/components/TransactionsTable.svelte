<script lang="ts">
	/** Insider transactions, sorted and paged by the server; CSV export covers every matching row
	 * (UI-6, UI-8, UI-9). */
	import { api, unwrap } from '#lib/api/client.js';
	import type { FeedQuery, FeedSort, SortOrder, Transaction } from '#lib/api/types.js';
	import TradeBadge from '#lib/components/TradeBadge.svelte';
	import * as Table from '#lib/components/ui/table/index.js';
	import { CSV_MAX_ROWS, csvUrl } from '#lib/feed.js';
	import {
		FLAG_LABELS,
		PRICE_FLAGS,
		dateTime,
		day,
		money,
		moneyExact,
		price,
		roleText,
		shares
	} from '#lib/format.js';

	type Sort = FeedSort;

	let {
		query,
		onSort,
		showIssuer = true,
		showOwners = true,
		pageSize = 100
	}: {
		query: FeedQuery;
		onSort: (sort: Sort, order: SortOrder) => void;
		showIssuer?: boolean;
		showOwners?: boolean;
		pageSize?: number;
	} = $props();

	let rows = $state<Transaction[]>([]);
	let nextCursor = $state<string | null>(null);
	let loading = $state(false);
	let error = $state('');
	let request = 0;

	async function load(q: FeedQuery, cursor: string | null) {
		const mine = ++request;
		loading = true;
		error = '';
		try {
			const page = unwrap(
				await api.GET('/api/insider/transactions', {
					params: { query: { ...q, limit: pageSize, ...(cursor ? { cursor } : {}) } }
				})
			);
			if (mine !== request) return; // the filters changed meanwhile
			rows = cursor ? [...rows, ...page.items] : page.items;
			nextCursor = page.next_cursor;
		} catch (e) {
			if (mine === request) error = e instanceof Error ? e.message : String(e);
		} finally {
			if (mine === request) loading = false;
		}
	}

	$effect(() => {
		const q = $state.snapshot(query);
		rows = [];
		nextCursor = null;
		void load(q, null);
	});

	const sort = $derived(query.sort ?? 'public');
	const order = $derived(query.order ?? 'desc');

	function sortBy(column: Sort) {
		onSort(column, column === sort && order === 'desc' ? 'asc' : 'desc');
	}

	function arrow(column: Sort): string {
		return column === sort ? (order === 'desc' ? ' ↓' : ' ↑') : '';
	}
</script>

{#snippet sortHeader(column: Sort, label: string, align = 'left')}
	<Table.Head
		class={align === 'right' ? 'text-right' : ''}
		aria-sort={column === sort ? (order === 'desc' ? 'descending' : 'ascending') : 'none'}
	>
		<button type="button" class="font-medium hover:underline" onclick={() => sortBy(column)}>
			{label}{arrow(column)}
		</button>
	</Table.Head>
{/snippet}

<div class="space-y-2">
	<Table.Root>
		<Table.Header>
			<Table.Row>
				{@render sortHeader('public', 'Disclosed')}
				{#if showIssuer}<Table.Head>Company</Table.Head>{/if}
				{#if showOwners}<Table.Head>Insider</Table.Head>{/if}
				<Table.Head>Type</Table.Head>
				{@render sortHeader('txn_date', 'Traded')}
				<Table.Head class="text-right">Shares</Table.Head>
				<Table.Head class="hidden text-right sm:table-cell">Price</Table.Head>
				{@render sortHeader('value', 'Value', 'right')}
				<Table.Head class="hidden text-right lg:table-cell">Owned after</Table.Head>
				<Table.Head>Filing</Table.Head>
			</Table.Row>
		</Table.Header>
		<Table.Body>
			{#each rows as txn (txn.id)}
				<Table.Row>
					<Table.Cell class="tabular" title={dateTime(txn.filing.accepted_at)}>
						{day(txn.filing.public_date)}
					</Table.Cell>
					{#if showIssuer}
						<Table.Cell class="max-w-56 truncate">
							<a href="/company/{txn.issuer.cik}" class="hover:underline">{txn.issuer.name}</a>
							{#if txn.issuer.ticker}
								<span class="ml-1 text-xs text-muted-foreground">{txn.issuer.ticker}</span>
							{/if}
						</Table.Cell>
					{/if}
					{#if showOwners}
						<Table.Cell class="max-w-56 truncate">
							{#if txn.owners.length}
								{@const owner = txn.owners[0]}
								<a href="/insider/{owner.cik}" class="hover:underline">{owner.name}</a>
								{#if txn.owners.length > 1}
									<span
										class="text-xs text-muted-foreground"
										title={txn.owners.map((o) => o.name).join('\n')}
									>
										+{txn.owners.length - 1}
									</span>
								{/if}
								<div class="truncate text-xs text-muted-foreground">
									{roleText(owner.roles, { short: true })}
								</div>
							{/if}
						</Table.Cell>
					{/if}
					<Table.Cell><TradeBadge {txn} /></Table.Cell>
					<Table.Cell class="tabular">{day(txn.txn_date)}</Table.Cell>
					<Table.Cell class="tabular text-right">
						{txn.acquired_disposed === 'D' ? '−' : ''}{shares(txn.shares)}
					</Table.Cell>
					<Table.Cell class="tabular hidden text-right sm:table-cell">
						{price(txn.price)}
					</Table.Cell>
					<Table.Cell class="tabular text-right" title={moneyExact(txn.value)}>
						{#if txn.flags.some((f) => PRICE_FLAGS.has(f))}
							<span
								class="text-estimate"
								title={txn.flags.map((f) => FLAG_LABELS[f] ?? f).join('\n')}
							>
								⚠ unchecked
							</span>
						{:else}
							{#if txn.flags.length}
								<span
									class="text-estimate"
									title={txn.flags.map((f) => FLAG_LABELS[f] ?? f).join('\n')}
									aria-label={txn.flags.map((f) => FLAG_LABELS[f] ?? f).join('. ')}
								>
									⚠
								</span>
							{/if}
							{money(txn.value)}
						{/if}
					</Table.Cell>
					<Table.Cell class="tabular hidden text-right lg:table-cell">
						{shares(txn.shares_owned_after)}
					</Table.Cell>
					<Table.Cell>
						{#if txn.filing.url}
							<a
								href={txn.filing.url}
								target="_blank"
								rel="noopener noreferrer"
								class="hover:underline"
								title="Original filing on EDGAR ({txn.filing.accession})"
							>
								{txn.filing.form_type} ↗
							</a>
						{:else}
							{txn.filing.form_type}
						{/if}
					</Table.Cell>
				</Table.Row>
			{:else}
				{#if !loading && !error}
					<Table.Row>
						<Table.Cell colspan={10} class="py-8 text-center text-muted-foreground">
							No transactions match these filters.
						</Table.Cell>
					</Table.Row>
				{/if}
			{/each}
		</Table.Body>
	</Table.Root>

	{#if error}<p class="text-sm text-destructive" role="alert">Could not load: {error}</p>{/if}

	<div class="flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
		<span>{rows.length.toLocaleString('en-US')} shown{nextCursor ? ', more available' : ''}</span>
		{#if nextCursor}
			<button
				type="button"
				class="rounded-md border px-3 py-1 text-foreground hover:bg-muted disabled:opacity-50"
				disabled={loading}
				onclick={() => load($state.snapshot(query), nextCursor)}
			>
				{loading ? 'Loading…' : 'Load more'}
			</button>
		{:else if loading}
			<span>Loading…</span>
		{/if}
		<a
			href={csvUrl(query)}
			class="ml-auto underline hover:text-foreground"
			title="Every matching row, up to {CSV_MAX_ROWS.toLocaleString('en-US')}"
			download
		>
			Download CSV
		</a>
		<span class="w-full text-xs">
			* derivative security. Shares disposed of are shown negative. Values are shares × price; rows
			with an implausible price are marked and get no value.
		</span>
	</div>
</div>
