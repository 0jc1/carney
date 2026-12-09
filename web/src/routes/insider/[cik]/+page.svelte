<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { api, unwrap } from '#lib/api/client.js';
	import type { FeedQuery, FeedSort, SortOrder, FilerDetail } from '#lib/api/types.js';
	import Freshness from '#lib/components/Freshness.svelte';
	import InsiderReturns from '#lib/components/InsiderReturns.svelte';
	import NoticesTable from '#lib/components/NoticesTable.svelte';
	import QuickFilters from '#lib/components/QuickFilters.svelte';
	import RelationshipsTable from '#lib/components/RelationshipsTable.svelte';
	import TransactionsTable from '#lib/components/TransactionsTable.svelte';
	import { day } from '#lib/format.js';

	let detail = $state<FilerDetail | null>(null);
	let error = $state('');
	let filters = $state<FeedQuery>({});

	$effect(() => {
		const cik = page.params.cik ?? '';
		detail = null;
		error = '';
		filters = {};
		api
			.GET('/api/filers/{cik}', { params: { path: { cik } } })
			.then(unwrap)
			.then((found) => {
				// A fund manager without insider filings: its page is the fund page.
				if (!found.has_insider_filings && found.is_manager) {
					void goto(`/fund/${found.cik}`, { replaceState: true });
					return;
				}
				detail = found;
			})
			.catch((e: unknown) => (error = e instanceof Error ? e.message : String(e)));
	});

	const query = $derived<FeedQuery>(detail ? { ...filters, filer_id: detail.id } : {});
</script>

<svelte:head><title>{detail ? `${detail.name} · ` : ''}carney</title></svelte:head>

{#if error}
	<p class="text-sm text-destructive" role="alert">
		{error.startsWith('404') ? `No insider with CIK ${page.params.cik} is loaded.` : error}
	</p>
{:else if !detail}
	<p class="text-sm text-muted-foreground">Loading…</p>
{:else}
	<div class="space-y-8">
		<header class="space-y-1">
			<h1 class="text-2xl font-semibold tracking-tight">{detail.name}</h1>
			<p class="text-sm text-muted-foreground">
				{detail.kind === 'entity' ? 'Entity' : 'Person'} · CIK {detail.cik}
				{#if detail.latest_public_date}· latest filing {day(detail.latest_public_date)}{/if}
				·
				<a href={detail.sec_url} target="_blank" rel="noopener noreferrer" class="underline">
					filings on EDGAR ↗
				</a>
				{#if detail.is_manager}
					· <a href="/fund/{detail.cik}" class="underline">13F holdings (fund page)</a>
				{/if}
			</p>
			<Freshness />
		</header>

		<section class="space-y-3">
			<h2 class="text-lg font-semibold">Companies</h2>
			<RelationshipsTable
				rows={detail.companies}
				show="company"
				filename="carney-insider-{detail.cik}-companies.csv"
			/>
		</section>

		<InsiderReturns cik={detail.cik} />

		<section class="space-y-3">
			<h2 class="text-lg font-semibold">Transactions</h2>
			<QuickFilters query={filters} onChange={(next: FeedQuery) => (filters = next)} />
			<TransactionsTable
				{query}
				showOwners={false}
				onSort={(sort: FeedSort, order: SortOrder) => (filters = { ...filters, sort, order })}
			/>
		</section>

		<section class="space-y-3">
			<div class="flex flex-wrap items-baseline justify-between gap-2">
				<h2 class="text-lg font-semibold">Proposed sales (Form 144)</h2>
				<Freshness source="sec-144" noun="Form 144 notices" />
			</div>
			{#key detail.cik}
				<NoticesTable
					seller={detail.cik}
					showSeller={false}
					pageSize={10}
					empty="No Form 144 notices by this insider are loaded"
				/>
			{/key}
		</section>
	</div>
{/if}
